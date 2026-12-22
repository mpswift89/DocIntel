"""RunStore: durable run checkpoints, approvals and batches (SQLite locally, Postgres/Cloud SQL on GCP
via RUN_STORE_URL). The engine checkpoints after every node, so a crashed worker resumes exactly where
it stopped (bus redelivery + idempotent CRM writes make that safe)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from cargamesh_common.settings import get_settings
from sqlalchemy import JSON, DateTime, Float, Integer, String, Text, create_engine, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class RunRow(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    batch_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    tracking: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(24), index=True, default="queued")
    outcome: Mapped[str | None] = mapped_column(String(48), nullable=True)
    current_node: Mapped[str | None] = mapped_column(String(40), nullable=True)
    state: Mapped[dict[str, Any]] = mapped_column(JSON)
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class ApprovalRow(Base):
    __tablename__ = "approvals"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    tracking: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), index=True, default="pending")
    reasons: Mapped[list[str]] = mapped_column(JSON)
    summary: Mapped[str] = mapped_column(Text, default="")
    proposal: Mapped[dict[str, Any]] = mapped_column(JSON)
    decision: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class BatchRow(Base):
    __tablename__ = "batches"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(32))
    total: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() + "Z" if dt else None


class RunStore:
    def __init__(self, url: str | None = None) -> None:
        url = url or get_settings().run_store_url or f"sqlite:///{get_settings().runtime_dir / 'orchestrator.db'}"
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
            if url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
        self.engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            from sqlalchemy import event

            @event.listens_for(self.engine, "connect")
            def _wal(conn, _):
                conn.execute("PRAGMA journal_mode=WAL")

        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    # ------------------------------------------------------------------ runs
    def _create_run(self, row: RunRow) -> None:
        with self.Session() as db:
            db.add(row)
            db.commit()

    async def create_run(self, *, run_id: str, tenant_id: str, tracking: str, state: dict[str, Any],
                         batch_id: str | None = None) -> None:
        row = RunRow(id=run_id, tenant_id=tenant_id, tracking=tracking, state=state, batch_id=batch_id,
                     status="queued", current_node="intake", steps=[])
        await asyncio.to_thread(self._create_run, row)

    def _save(self, run_id: str, fields: dict[str, Any]) -> None:
        with self.Session() as db:
            row = db.get(RunRow, run_id)
            for k, v in fields.items():
                setattr(row, k, v)
            db.commit()

    async def save_run(self, run_id: str, **fields: Any) -> None:
        await asyncio.to_thread(self._save, run_id, fields)

    def _get(self, run_id: str) -> RunRow | None:
        with self.Session() as db:
            return db.get(RunRow, run_id)

    async def get_run(self, run_id: str) -> RunRow | None:
        return await asyncio.to_thread(self._get, run_id)

    def _list(self, tenant_id: str | None, status: str | None, batch_id: str | None, limit: int, offset: int) -> list[RunRow]:
        with self.Session() as db:
            stmt = select(RunRow)
            if tenant_id:
                stmt = stmt.where(RunRow.tenant_id == tenant_id)
            if status:
                stmt = stmt.where(RunRow.status.in_(status.split(",")))
            if batch_id:
                stmt = stmt.where(RunRow.batch_id == batch_id)
            return list(db.scalars(stmt.order_by(RunRow.updated_at.desc()).limit(limit).offset(offset)))

    async def list_runs(self, tenant_id: str | None = None, status: str | None = None, batch_id: str | None = None,
                        limit: int = 50, offset: int = 0) -> list[RunRow]:
        return await asyncio.to_thread(self._list, tenant_id, status, batch_id, limit, offset)

    def _metrics(self, tenant_id: str | None, batch_id: str | None) -> dict[str, Any]:
        with self.Session() as db:
            stmt = select(RunRow.status, func.count(), func.avg(RunRow.duration_ms), func.sum(RunRow.llm_cost_usd),
                          func.sum(RunRow.tool_calls))
            if tenant_id:
                stmt = stmt.where(RunRow.tenant_id == tenant_id)
            if batch_id:
                stmt = stmt.where(RunRow.batch_id == batch_id)
            rows = db.execute(stmt.group_by(RunRow.status)).all()
            outcomes_stmt = select(RunRow.outcome, func.count())
            if tenant_id:
                outcomes_stmt = outcomes_stmt.where(RunRow.tenant_id == tenant_id)
            if batch_id:
                outcomes_stmt = outcomes_stmt.where(RunRow.batch_id == batch_id)
            outcomes = dict(db.execute(outcomes_stmt.group_by(RunRow.outcome)).all())
        by_status = {r[0]: r[1] for r in rows}
        total = sum(by_status.values())
        done = sum(v for k, v in by_status.items() if k in ("completed", "held", "failed"))
        return {
            "total": total, "by_status": by_status, "by_outcome": {k or "pending": v for k, v in outcomes.items()},
            "finished": done, "progress": round(done / total, 4) if total else 0.0,
            "avg_duration_ms": round(sum((r[2] or 0) * r[1] for r in rows) / total, 1) if total else 0.0,
            "llm_cost_usd": round(sum(r[3] or 0 for r in rows), 6),
            "tool_calls": int(sum(r[4] or 0 for r in rows)),
        }

    async def metrics(self, tenant_id: str | None = None, batch_id: str | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(self._metrics, tenant_id, batch_id)

    # -------------------------------------------------------------- approvals
    def _add_approval(self, row: ApprovalRow) -> None:
        with self.Session() as db:
            existing = db.scalar(select(ApprovalRow).where(ApprovalRow.run_id == row.run_id, ApprovalRow.status == "pending"))
            if existing:  # re-entering the gate on redelivery must not duplicate the approval
                return
            db.add(row)
            db.commit()

    async def add_approval(self, row: ApprovalRow) -> None:
        await asyncio.to_thread(self._add_approval, row)

    def _pending_for_run(self, run_id: str) -> ApprovalRow | None:
        with self.Session() as db:
            return db.scalar(select(ApprovalRow).where(ApprovalRow.run_id == run_id, ApprovalRow.status == "pending"))

    async def pending_approval_for_run(self, run_id: str) -> ApprovalRow | None:
        return await asyncio.to_thread(self._pending_for_run, run_id)

    def _get_approval(self, approval_id: str) -> ApprovalRow | None:
        with self.Session() as db:
            return db.get(ApprovalRow, approval_id)

    async def get_approval(self, approval_id: str) -> ApprovalRow | None:
        return await asyncio.to_thread(self._get_approval, approval_id)

    def _decide(self, approval_id: str, status: str, decision: dict[str, Any]) -> bool:
        with self.Session() as db:
            row = db.get(ApprovalRow, approval_id)
            if row is None or row.status != "pending":
                return False
            row.status, row.decision, row.decided_at = status, decision, now()
            db.commit()
            return True

    async def decide_approval(self, approval_id: str, status: str, decision: dict[str, Any]) -> bool:
        return await asyncio.to_thread(self._decide, approval_id, status, decision)

    def _list_approvals(self, tenant_id: str | None, status: str | None, limit: int) -> list[ApprovalRow]:
        with self.Session() as db:
            stmt = select(ApprovalRow)
            if tenant_id:
                stmt = stmt.where(ApprovalRow.tenant_id == tenant_id)
            if status:
                stmt = stmt.where(ApprovalRow.status == status)
            return list(db.scalars(stmt.order_by(ApprovalRow.created_at.desc()).limit(limit)))

    async def list_approvals(self, tenant_id: str | None = None, status: str | None = "pending",
                             limit: int = 100) -> list[ApprovalRow]:
        return await asyncio.to_thread(self._list_approvals, tenant_id, status, limit)

    # ---------------------------------------------------------------- batches
    def _add_batch(self, row: BatchRow) -> None:
        with self.Session() as db:
            db.add(row)
            db.commit()

    async def add_batch(self, batch_id: str, tenant_id: str, source: str, total: int) -> None:
        await asyncio.to_thread(self._add_batch, BatchRow(id=batch_id, tenant_id=tenant_id, source=source, total=total))

    def _list_batches(self, tenant_id: str | None, limit: int) -> list[BatchRow]:
        with self.Session() as db:
            stmt = select(BatchRow)
            if tenant_id:
                stmt = stmt.where(BatchRow.tenant_id == tenant_id)
            return list(db.scalars(stmt.order_by(BatchRow.created_at.desc()).limit(limit)))

    async def list_batches(self, tenant_id: str | None = None, limit: int = 20) -> list[BatchRow]:
        return await asyncio.to_thread(self._list_batches, tenant_id, limit)


def run_summary(r: RunRow) -> dict[str, Any]:
    st = r.state or {}
    return {
        "id": r.id, "tenant_id": r.tenant_id, "batch_id": r.batch_id, "tracking": r.tracking, "status": r.status,
        "outcome": r.outcome, "current_node": r.current_node, "error": r.error,
        "casillero": (st.get("client") or {}).get("casillero"), "client_name": (st.get("client") or {}).get("name"),
        "customs_value_usd": st.get("customs_value_usd"),
        "duties_usd": (st.get("duties") or {}).get("total_duties_usd"),
        "billing_total_usd": (st.get("billing") or {}).get("total_usd"),
        "review_reasons": st.get("review_reasons", []), "hold_reason": (st.get("hold") or {}).get("reason"),
        "categories": sorted({i["category"] for i in st.get("items", [])}),
        "llm_cost_usd": r.llm_cost_usd, "tool_calls": r.tool_calls, "duration_ms": r.duration_ms,
        "created_at": _iso(r.created_at), "updated_at": _iso(r.updated_at),
    }


def approval_view(a: ApprovalRow) -> dict[str, Any]:
    return {"id": a.id, "run_id": a.run_id, "tenant_id": a.tenant_id, "tracking": a.tracking, "status": a.status,
            "reasons": a.reasons, "summary": a.summary, "proposal": a.proposal, "decision": a.decision,
            "created_at": _iso(a.created_at), "decided_at": _iso(a.decided_at)}
