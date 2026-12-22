"""FastAPI service.

    GET  /healthz                    liveness (process is up)
    GET  /readyz                     readiness (Tesseract present, LLM provider reachable)
    GET  /v1/info                    provider, models, thresholds, field catalogue
    POST /v1/extract                 synchronous: upload -> ExtractionResult
    POST /v1/jobs                    asynchronous: upload -> 202 + job id
    GET  /v1/jobs                    list (filter: decision, state, reviewed)
    GET  /v1/jobs/{id}               job + result
    GET  /v1/jobs/{id}/document      the original upload (for a review UI)
    POST /v1/jobs/{id}/review        human decision on a needs_review job
    DELETE /v1/jobs/{id}             erase a document and its data (admin)
    GET  /v1/audit                   who did what (auditor, admin)

Callers and roles: api/auth.py.

Run:  uv run docintel serve   (or: uvicorn docintel.api.app:app)
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse

from docintel import PIPELINE_VERSION, __version__
from docintel.api.auth import Authenticator, Principal
from docintel.api.jobs import JobStore
from docintel.api.schemas import JobAccepted, JobSummary, JobView, ReviewRequest, summary
from docintel.config import Settings, get_settings
from docintel.errors import DocIntelError, DocumentTooLargeError
from docintel.fields import FIELD_SPECS
from docintel.ingest.loader import sniff_type
from docintel.ingest.ocr import ensure_tesseract
from docintel.llm import Tier
from docintel.logging_setup import configure_logging
from docintel.models import ExtractionResult
from docintel.pipeline import Pipeline

log = logging.getLogger("docintel.api")


async def read_upload(file: UploadFile, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while chunk := await file.read(1 << 20):
        size += len(chunk)
        if size > limit:
            raise DocumentTooLargeError(f"File exceeds {limit // (1024 * 1024)} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def _safe_name(name: str | None) -> str:
    base = (name or "document").replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(c for c in base if c.isprintable())[:200] or "document"


def create_app(
    settings: Settings | None = None, pipeline: Pipeline | None = None, auth: Authenticator | None = None
) -> FastAPI:
    settings = settings or get_settings()
    auth = auth or Authenticator(settings)
    submitter, reader, reviewer, auditor, eraser = (
        Depends(auth.require(p)) for p in ("submit", "read", "review", "audit", "erase")
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging(settings.log_level, settings.log_json)
        app.state.pipeline = pipeline or Pipeline(settings)
        app.state.store = JobStore(settings.data_dir / "jobs.sqlite3")
        app.state.uploads = settings.data_dir / "uploads"
        app.state.uploads.mkdir(parents=True, exist_ok=True)
        app.state.slots = threading.BoundedSemaphore(settings.max_concurrency)
        app.state.executor = ThreadPoolExecutor(max_workers=settings.max_concurrency, thread_name_prefix="job")
        for job_id in app.state.store.unfinished():  # crash recovery
            app.state.executor.submit(_run_job, app, job_id)
        log.info("service started", extra={"provider": settings.llm_provider, "version": __version__})
        stop = threading.Event()
        if settings.retention_days:
            threading.Thread(target=_purge_daily, args=(app, settings.retention_days, stop), daemon=True).start()
        yield
        stop.set()
        app.state.executor.shutdown(wait=False, cancel_futures=True)
        app.state.store.close()
        app.state.pipeline.provider.close()

    app = FastAPI(
        title="docintel",
        version=__version__,
        summary="Document intelligence: grounded, verified invoice/receipt extraction with confidence routing.",
        lifespan=lifespan,
    )

    # -- cross-cutting ----------------------------------------------------------------

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        log.info(
            "request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return response

    @app.exception_handler(DocIntelError)
    async def docintel_error(_: Request, exc: DocIntelError):
        return JSONResponse(status_code=exc.http_status, content={"error": exc.to_dict()})

    def process_guarded(data: bytes, filename: str) -> ExtractionResult:
        with app.state.slots:  # shared by sync requests and job workers
            return app.state.pipeline.process(data, filename)

    app.state.process_guarded = process_guarded

    # -- probes -------------------------------------------------------------------------

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict:
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", tags=["ops"])
    def readyz():
        checks: dict = {}
        try:
            checks["tesseract"] = {"ok": True, "version": ensure_tesseract(settings)}
        except DocIntelError as exc:
            checks["tesseract"] = {"ok": False, **exc.to_dict()}
        checks["llm"] = app.state.pipeline.provider.health()
        ok = all(c.get("ok") for c in checks.values())
        return JSONResponse(status_code=200 if ok else 503, content={"ready": ok, "checks": checks})

    @app.get("/v1/info", tags=["ops"])
    def info(who: Principal = reader) -> dict:
        provider = app.state.pipeline.provider
        return {
            "version": __version__,
            "you": {"name": who.name, "role": who.role},
            "pipeline_version": PIPELINE_VERSION,
            "provider": provider.name,
            "models": {"fast": provider.model_for(Tier.FAST), "strong": provider.model_for(Tier.STRONG)},
            "escalation": settings.escalation_enabled and provider.supports_escalation,
            "auto_approve_threshold": settings.auto_approve_threshold,
            "required_fields": settings.required_fields,
            "fields": [{"name": s.name, "kind": s.kind, "description": s.description} for s in FIELD_SPECS],
            "limits": {"max_upload_mb": settings.max_upload_mb, "max_pages": settings.max_pages},
        }

    # -- extraction ---------------------------------------------------------------------

    @app.post("/v1/extract", tags=["extraction"], response_model=ExtractionResult)
    async def extract(who: Principal = submitter, file: UploadFile = File(...)) -> ExtractionResult:
        data = await read_upload(file, settings.max_upload_bytes)
        result = await run_in_threadpool(process_guarded, data, _safe_name(file.filename))
        await run_in_threadpool(app.state.store.audit, who.name, "document.extracted", sha256=result.document_id,
                                decision=result.decision.status)  # fmt: skip
        return result

    @app.post("/v1/jobs", tags=["jobs"], status_code=202, response_model=JobAccepted)
    async def submit(who: Principal = submitter, file: UploadFile = File(...)) -> JobAccepted:
        data = await read_upload(file, settings.max_upload_bytes)
        sniff_type(data)  # reject unsupported files now, not in the worker
        sha = hashlib.sha256(data).hexdigest()
        path = app.state.uploads / f"{uuid.uuid4().hex}.bin"
        path.write_bytes(data)
        job_id = app.state.store.create(_safe_name(file.filename), sha, path)
        app.state.store.audit(who.name, "document.submitted", job_id, sha256=sha)
        app.state.executor.submit(_run_job, app, job_id)
        return JobAccepted(job_id=job_id, state="queued", status_url=f"/v1/jobs/{job_id}")

    @app.get("/v1/jobs", tags=["jobs"], response_model=list[JobSummary])
    def list_jobs(
        _: Principal = reader,
        decision: Literal["auto_approved", "needs_review"] | None = None,
        state: Literal["queued", "processing", "done", "failed"] | None = None,
        reviewed: bool | None = None,
        limit: int = Query(50, ge=1, le=500),
    ) -> list[dict]:
        return [
            summary(j) for j in app.state.store.list(decision=decision, state=state, reviewed=reviewed, limit=limit)
        ]

    def _job_or_404(job_id: str) -> dict:
        job = app.state.store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job

    @app.get("/v1/jobs/{job_id}", tags=["jobs"], response_model=JobView)
    def get_job(job_id: str, _: Principal = reader) -> dict:
        return _view(job_id)

    def _view(job_id: str) -> dict:
        job = _job_or_404(job_id)
        return {**summary(job), "error": job.get("error"), "result": job.get("result"), "review": job.get("review")}

    @app.get("/v1/jobs/{job_id}/document", tags=["jobs"])
    def get_document(job_id: str, who: Principal = reader) -> FileResponse:
        job = _job_or_404(job_id)
        app.state.store.audit(who.name, "document.viewed", job_id)
        return FileResponse(job["upload_path"], filename=job["filename"], media_type="application/octet-stream")

    @app.post("/v1/jobs/{job_id}/review", tags=["jobs"], response_model=JobView)
    def review(job_id: str, body: ReviewRequest, who: Principal = reviewer) -> dict:
        job = _job_or_404(job_id)
        if job["state"] != "done":
            raise HTTPException(status_code=409, detail=f"job is {job['state']}; only finished jobs can be reviewed")
        values = {k: (f["value"] if f["found"] else None) for k, f in job["result"]["fields"].items()}
        record = {
            **body.model_dump(),
            # The name comes from the sign-in. Without authentication (one local user) the caller may give it.
            "reviewer": who.name if settings.auth_enabled else body.reviewer or who.name,
            "reviewed_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "pipeline_decision": job["decision"],
            "final_values": {**values, **body.corrections} if body.action == "approve" else None,
        }
        app.state.store.set_review(job_id, record)
        action = "job.approved" if body.action == "approve" else "job.rejected"
        replaced = job.get("review") is not None
        app.state.store.audit(record["reviewer"], action, job_id, corrected=sorted(body.corrections), replaced=replaced)
        log.info("job reviewed", extra={"job_id": job_id, "action": body.action, "corrected": sorted(body.corrections)})
        return _view(job_id)

    @app.delete("/v1/jobs/{job_id}", tags=["jobs"], status_code=204)
    def erase(job_id: str, reason: str = Query(min_length=3, max_length=200), who: Principal = eraser) -> None:
        """Erase one document on request (Law 172-13 gives people that right). The audit log records who and why."""
        if _job_or_404(job_id)["state"] == "processing":
            raise HTTPException(status_code=409, detail="the job is being processed; try again in a moment")
        app.state.store.erase(job_id)
        app.state.store.audit(who.name, "job.erased", job_id, reason=reason)

    @app.get("/v1/audit", tags=["audit"])
    def audit(
        _: Principal = auditor, job_id: str | None = None, after: int = 0, limit: int = Query(200, ge=1, le=1000)
    ) -> dict:
        entries = app.state.store.audit_entries(job_id=job_id, after=after, limit=limit)
        return {"entries": entries, "chain": app.state.store.verify_audit()}

    return app


def _purge_daily(app: FastAPI, days: int, stop: threading.Event) -> None:
    while True:
        try:
            outcome = app.state.store.purge(days, "retention")
            log.info("retention", extra={"days": days, **outcome})
        except Exception:  # keep trying tomorrow; the failure is in the log
            log.exception("retention failed")
        if stop.wait(24 * 3600):
            return


def _run_job(app: FastAPI, job_id: str) -> None:
    store: JobStore = app.state.store
    job = store.get(job_id)
    if job is None:
        return
    store.mark_processing(job_id)
    try:
        with open(job["upload_path"], "rb") as fh:
            data = fh.read()
        store.finish(job_id, app.state.process_guarded(data, job["filename"]))
    except DocIntelError as exc:
        store.fail(job_id, exc.to_dict())
    except Exception as exc:  # never lose a job silently
        log.exception("job crashed", extra={"job_id": job_id})
        store.fail(job_id, {"code": "internal_error", "message": str(exc)[:500]})


def __getattr__(name: str):
    # Lazy module-level ``app`` for `uvicorn docintel.api.app:app`, so importing this
    # module (tests, CLI) does not read settings or build a pipeline.
    if name == "app":
        return create_app()
    raise AttributeError(name)
