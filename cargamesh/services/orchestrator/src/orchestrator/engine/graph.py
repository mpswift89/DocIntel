"""Native graph engine for the per-package agent pipeline.

Why not a free-form LLM loop: courier billing must be deterministic, auditable and resumable. The graph
is explicit (nodes + conditional edges), every node is an agent with its own tools/LLM tasks, state is
checkpointed after each node, and the review gate can INTERRUPT a run until a human decides; resume
continues from the checkpoint. LLMs are used inside nodes (extraction, classification, drafting) via
the multi-model router, with validation and fallback.

    intake -> prealert_match -> invoice_verify -> tariff_classify -> compliance -> valuation
           -> billing_quote -> review_gate -(interrupt/approve)-> crm_commit -> notify_client -> END
    any node may route to `hold` (writes the hold + drafted client message to the CRM) -> END
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from cargamesh_common.domain import AgentEvent, ApprovalDecision, utcnow
from cargamesh_common.llm import BaseLLMRouter, LLMRequest, LLMResponse
from cargamesh_common.rules import load_tariff_rules
from cargamesh_common.settings import get_settings

from ..gateway import ToolGateway
from ..hub import EventHub
from ..store import RunStore
from .state import Approval, RunState

log = logging.getLogger(__name__)
TERMINAL = ("completed", "held", "failed")


@dataclass
class AgentResult:
    next: str | None
    summary: str
    status: Literal["ok", "hold", "interrupt"] = "ok"
    output: dict[str, Any] = field(default_factory=dict)


class Agent(Protocol):
    name: str
    label: str
    description: str

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult: ...


@dataclass
class NodeContext:
    """What an agent may touch while running one node: MCP tools, the LLM router, events."""

    engine: Engine
    run_id: str
    tenant_id: str
    node: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)

    @property
    def rules(self):
        return load_tariff_rules()

    async def tool(self, server: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        def observe(record: dict[str, Any]) -> None:
            self.tool_calls.append(record)

        result = await self.engine.gateway.call(server, tool, args, observer=observe)
        await self.emit("tool_call", self.tool_calls[-1])
        return result

    async def llm(self, req: LLMRequest) -> LLMResponse:
        resp = await self.engine.router.route(req)
        record = {"task": req.task, "provider": resp.provider, "model": resp.model, "fallback": resp.fallback_used,
                  "latency_ms": resp.latency_ms, "cost_usd": resp.cost_usd, "tokens_in": resp.tokens_in,
                  "tokens_out": resp.tokens_out, "attempts": [a.model_dump() for a in resp.attempts]}
        self.llm_calls.append(record)
        await self.emit("llm_call", record)
        return resp

    def idem(self, action: str) -> str:
        """Deterministic idempotency key: a redelivered run produces the same key, so no double writes."""
        return f"{self.run_id}:{action}"

    async def emit(self, type_: str, data: dict[str, Any]) -> None:
        await self.engine.emit(self.tenant_id, self.run_id, type_, data, node=self.node)


class Engine:
    def __init__(self, gateway: ToolGateway, router: BaseLLMRouter, store: RunStore, hub: EventHub,
                 agents: dict[str, Agent]) -> None:
        self.gateway, self.router, self.store, self.hub, self.agents = gateway, router, store, hub, agents
        self._locks: dict[str, asyncio.Lock] = {}
        self.max_steps = 40

    async def emit(self, tenant_id: str, run_id: str | None, type_: str, data: dict[str, Any],
                   node: str | None = None, batch_id: str | None = None) -> None:
        await self.hub.publish(AgentEvent(type=type_, tenant_id=tenant_id, run_id=run_id, node=node,
                                          batch_id=batch_id, data=data))

    def graph(self) -> dict[str, Any]:
        """Static description of the pipeline for the dashboard."""
        order = ["intake", "prealert_match", "invoice_verify", "tariff_classify", "compliance", "valuation",
                 "billing_quote", "review_gate", "crm_commit", "notify_client", "hold"]
        edges = [(a, b) for a, b in zip(order[:-2], order[1:-1], strict=False)]
        edges += [(n, "hold") for n in ("intake", "invoice_verify", "compliance", "review_gate", "crm_commit")]
        return {"nodes": [{"id": n, "label": self.agents[n].label, "description": self.agents[n].description}
                          for n in order], "edges": [{"source": a, "target": b} for a, b in edges]}

    # ------------------------------------------------------------------ API
    async def submit(self, scan: dict[str, Any], *, batch_id: str | None = None) -> str:
        run_id = f"run_{uuid.uuid4().hex[:16]}"
        state = RunState(run_id=run_id, tenant_id=scan["tenant_id"], batch_id=batch_id, scan=scan)
        await self.store.create_run(run_id=run_id, tenant_id=state.tenant_id, tracking=state.scan.tracking,
                                    state=state.model_dump(mode="json"), batch_id=batch_id)
        await self.emit(state.tenant_id, run_id, "run_queued", {"tracking": state.scan.tracking}, batch_id=batch_id)
        return run_id

    async def execute(self, run_id: str) -> str:
        """Run (or continue) a run until it ends or interrupts. Safe to call twice (bus redelivery)."""
        lock = self._locks.setdefault(run_id, asyncio.Lock())
        async with lock:
            row = await self.store.get_run(run_id)
            if row is None:
                raise KeyError(run_id)
            if row.status in ("completed", "held", "awaiting_approval"):
                return row.status  # failed runs may be retried from their checkpoint
            state = RunState.model_validate(row.state)
            steps = list(row.steps or [])
            node = row.current_node or "intake"
            t_run = time.perf_counter()
            cost, ncalls = row.llm_cost_usd, row.tool_calls
            await self.store.save_run(run_id, status="running")
            if not steps:
                await self.emit(state.tenant_id, run_id, "run_started", {"tracking": state.scan.tracking},
                                batch_id=state.batch_id)
            status = "running"
            try:
                for _ in range(self.max_steps):
                    if node is None:
                        status = "held" if state.outcome in ("held", "rejected") else "completed"
                        break
                    agent = self.agents[node]
                    ctx = NodeContext(self, run_id, state.tenant_id, node)
                    await ctx.emit("node_started", {"label": agent.label})
                    t0 = time.perf_counter()
                    started = utcnow()
                    try:
                        result = await agent.run(state, ctx)
                    except Exception as exc:
                        steps.append(self._step(len(steps), node, agent, started, t0, "error", f"{type(exc).__name__}: {exc}",
                                                {}, ctx, None))
                        raise
                    steps.append(self._step(len(steps), node, agent, started, t0, result.status, result.summary,
                                            result.output, ctx, result.next))
                    cost += sum(c["cost_usd"] for c in ctx.llm_calls)
                    ncalls += len(ctx.tool_calls)
                    await ctx.emit("node_completed", {"status": result.status, "summary": result.summary,
                                                      "next": result.next, "output": result.output})
                    if result.status == "interrupt":
                        status = "awaiting_approval"
                        await self.store.save_run(run_id, status=status, current_node=node, steps=steps,
                                                  state=state.model_dump(mode="json"), llm_cost_usd=cost,
                                                  tool_calls=ncalls, duration_ms=row.duration_ms + (time.perf_counter() - t_run) * 1000)
                        await self.emit(state.tenant_id, run_id, "run_interrupted",
                                        {"reasons": state.review_reasons}, batch_id=state.batch_id)
                        return status
                    node = result.next
                    await self.store.save_run(run_id, current_node=node, steps=steps, state=state.model_dump(mode="json"),
                                              llm_cost_usd=cost, tool_calls=ncalls)
                else:
                    raise RuntimeError("max steps exceeded")
            except Exception as exc:
                log.exception("run %s failed at %s", run_id, node)
                await self.store.save_run(run_id, status="failed", error=f"{node}: {exc}", steps=steps,
                                          state=state.model_dump(mode="json"), current_node=node,
                                          duration_ms=row.duration_ms + (time.perf_counter() - t_run) * 1000)
                await self.emit(state.tenant_id, run_id, "run_failed", {"node": node, "error": str(exc)},
                                batch_id=state.batch_id)
                raise
            await self.store.save_run(run_id, status=status, outcome=state.outcome, current_node=None, steps=steps,
                                      state=state.model_dump(mode="json"), llm_cost_usd=cost, tool_calls=ncalls,
                                      duration_ms=row.duration_ms + (time.perf_counter() - t_run) * 1000)
            await self.emit(state.tenant_id, run_id, "run_completed",
                            {"status": status, "outcome": state.outcome, "tracking": state.scan.tracking,
                             "billing_total_usd": state.billing.total_usd if state.billing else None,
                             "hold_reason": state.hold.reason if state.hold else None},
                            batch_id=state.batch_id)
            return status

    async def decide(self, approval_id: str, decision: ApprovalDecision) -> dict[str, Any]:
        approval = await self.store.get_approval(approval_id)
        if approval is None:
            raise KeyError(approval_id)
        if approval.status != "pending":
            raise ValueError(f"approval already {approval.status}")
        row = await self.store.get_run(approval.run_id)
        state = RunState.model_validate(row.state)
        state.approval = Approval(approval_id=approval_id, decision=decision.decision, approver=decision.approver,
                                  comment=decision.comment,
                                  customs_value_override_usd=decision.customs_value_override_usd)
        # an override changes the numbers: recompute valuation + billing, then pass the gate again
        resume_at = "valuation" if decision.customs_value_override_usd is not None and decision.decision == "approve" else "review_gate"
        if not await self.store.decide_approval(approval_id, "approved" if decision.decision == "approve" else "rejected",
                                                decision.model_dump()):
            raise ValueError("approval was decided concurrently")
        await self.store.save_run(row.id, status="queued", current_node=resume_at, state=state.model_dump(mode="json"))
        await self.emit(state.tenant_id, row.id, "approval_decided",
                        {"approval_id": approval_id, **decision.model_dump()}, batch_id=state.batch_id)
        return {"run_id": row.id, "resume_at": resume_at}

    @staticmethod
    def _step(idx: int, node: str, agent: Agent, started, t0: float, status: str, summary: str,
              output: dict[str, Any], ctx: NodeContext, nxt: str | None) -> dict[str, Any]:
        return {"id": f"s{idx}", "index": idx, "node": node, "label": agent.label, "status": status,
                "summary": summary, "output": output, "started_at": started.isoformat(),
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1), "tool_calls": ctx.tool_calls,
                "llm_calls": ctx.llm_calls, "next": nxt}


def default_settings_profile() -> str:
    return get_settings().llm_profile_name
