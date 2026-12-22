"""The whole request, top to bottom, in one readable generator.

    guard input -> route -> (SQL tool | retrieve -> rerank) -> assemble prompt -> call model -> validate/repair
                -> check grounding -> guard output

Role: orchestration only. Every step is a plain function call you can step into, and each one adds a trace stage.
Production failure mode: the streaming and non-streaming endpoints grow into two pipelines with different guardrails.
    Here `/chat` simply drains the same generator that `/chat/stream` forwards.
Interview talking point: "Routing, clarifying and refusing cost no model call. The cheapest LLM call is the one the
    pipeline avoids."

Usage: python -m app.pipeline "How much is the late fee?" [--trace]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Generator, Iterator
from typing import Any

import structlog
from pydantic import BaseModel

from app.config import Settings, load_settings, parse_cli_overrides
from app.llm.decoding import DecodingParams
from app.llm.provider import LLMError, LLMRequest, LLMResponse, Provider, make_provider
from app.llm.router import RouteDecision, route
from app.llm.structured import AnswerExtractor, StructuredResult, generate_structured_events
from app.observability import Trace, configure_logging, log
from app.prompting.composer import ComposedPrompt, compose
from app.prompting.guardrails import REFUSAL_TEXT, check_input, check_output, quarantine_sources
from app.rag.agentic import agentic_search
from app.rag.citations import Source, check_grounding
from app.rag.search import SearchResult
from app.schemas import ChatResult, Route, SupportAnswer, Turn, Usage
from app.tools.courier_tools import CourierTools, ToolResult
from app.tools.seed_db import ensure_seeded

FALLBACK_TEXT = "I could not prepare a reliable answer. A colleague will take over this conversation."


class ChatRequest(BaseModel):
    query: str
    history: list[Turn] = []
    client_code: str | None = None  # the signed-in customer; limits SQL lookups to their own rows
    doc_types: list[str] | None = None  # metadata pre-filter for retrieval


class Event(BaseModel):
    type: str  # "stage" | "token" | "result"
    data: dict[str, Any]


def run(request: ChatRequest, settings: Settings, provider: Provider | None = None) -> ChatResult:
    result: ChatResult | None = None
    for event in run_events(request, settings, provider, stream=False):
        if event.type == "result":
            result = ChatResult.model_validate(event.data)
    if result is None:
        raise RuntimeError("the pipeline ended without a result")
    return result


def run_events(
    request: ChatRequest, settings: Settings, provider: Provider | None = None, stream: bool = True
) -> Iterator[Event]:
    trace = Trace()
    # Every log line of this request now carries the trace id, including lines from deeper modules.
    with structlog.contextvars.bound_contextvars(trace_id=trace.trace_id):
        sent = 0
        for event in _steps(request, settings, provider or make_provider(settings), trace, stream):
            for stage in trace.stages[sent:]:
                yield Event(type="stage", data=stage.model_dump(mode="json"))
            sent = len(trace.stages)
            if event is not None:
                yield event


def _steps(
    request: ChatRequest, settings: Settings, provider: Provider, trace: Trace, stream: bool
) -> Iterator[Event | None]:
    """Yields None after a stage finishes, so the caller can forward the trace while the request is still running."""
    usage = Usage()
    guard_cfg = settings.guardrails

    # 1. Input guardrails -------------------------------------------------------------------------------------
    with trace.stage("input_guard", "app/prompting/guardrails.py", "guardrails.block_injection") as stage:
        checked = check_input(request.query, guard_cfg.block_injection, guard_cfg.redact_pii)
        stage.detail = checked.model_dump()
    yield None
    if checked.blocked:
        yield _finish(trace, usage, Route.REFUSE, "refused", REFUSAL_TEXT[checked.reason])
        return
    query = checked.clean_query

    # 2. Routing ----------------------------------------------------------------------------------------------
    with trace.stage("route", "app/llm/router.py", "router.mode") as stage:
        decision, llm_routing = route(query, settings, provider)
        stage.detail = decision.model_dump(mode="json")
        if llm_routing:
            _add_usage(usage, [a.response for a in llm_routing.attempts])
            stage.ms = round(sum(a.response.latency_ms for a in llm_routing.attempts), 2)
    yield None
    if decision.route == Route.REFUSE:
        yield _finish(trace, usage, decision.route, "refused", REFUSAL_TEXT["out_of_scope"])
        return
    if decision.route == Route.CLARIFY:
        yield _finish(trace, usage, decision.route, "clarify", decision.clarify_question)
        return

    # 3. Evidence: live rows or policy chunks -----------------------------------------------------------------
    if decision.route in {Route.SQL_TRACKING, Route.SQL_INVOICE}:
        with trace.stage("sql_tool", "app/tools/courier_tools.py", "app.db_path") as stage:
            tool = _call_tool(decision, request.client_code, settings)
            stage.detail = tool.model_dump(mode="json")
        yield None
        if not tool.ok:
            # "No such record" needs no language model, and must not be embellished by one.
            yield _finish(
                trace, usage, decision.route, "answered", tool.text, needs_human=tool.error != "not_found"
            )
            return
        sources = [Source(source_id=tool.source_id, text=tool.text)]
    else:
        looked = agentic_search(query, settings, provider, request.doc_types)
        found = looked.found
        _add_usage(usage, looked.responses)
        if settings.rag.rewrite.enabled:
            with trace.stage("rewrite", "app/rag/agentic.py", "rag.rewrite.min_strength") as stage:
                stage.ms = looked.extra_ms
                stage.detail = looked.model_dump(mode="json", exclude={"found", "responses"})
        _trace_search(trace, found, settings)
        yield None
        sources = [Source(source_id=hit.chunk.chunk_id, text=hit.chunk.text) for hit in found.selected]
        sources, flagged = quarantine_sources(sources) if guard_cfg.block_injection else (sources, {})
        if flagged:
            with trace.stage(
                "source_guard", "app/prompting/guardrails.py", "guardrails.block_injection"
            ) as stage:
                stage.detail = {"quarantined": flagged}
            yield None

    # 4. Prompt assembly --------------------------------------------------------------------------------------
    with trace.stage("prompt", "app/prompting/composer.py", "prompt.template") as stage:
        prompt = compose(query, sources, request.history, settings)
        stage.detail = prompt.model_dump(mode="json", exclude={"sources_used"})
    yield None

    # 5. Model call with validation and repair ----------------------------------------------------------------
    result = yield from _generate(prompt, settings, provider, trace, stream)
    _add_usage(usage, [a.response for a in result.attempts])
    yield None
    if result.value is None:
        yield _finish(
            trace, usage, decision.route, "fallback", FALLBACK_TEXT, needs_human=True, sources=prompt.sources_used,
            schema_valid=False, first_try_valid=False, attempts=len(result.attempts),
        )  # fmt: skip
        return
    reply = result.value

    # 6. Output checks ----------------------------------------------------------------------------------------
    grounding = None
    if guard_cfg.check_grounding:
        with trace.stage("grounding", "app/rag/citations.py", "guardrails.min_claim_support") as stage:
            grounding = check_grounding(reply.answer, prompt.sources_used, guard_cfg.min_claim_support)
            stage.detail = grounding.model_dump()
        yield None
    with trace.stage("output_guard", "app/prompting/guardrails.py", "guardrails.redact_pii") as stage:
        output = check_output(reply.answer, guard_cfg.redact_pii)
        stage.detail = output.model_dump()
    yield None
    supplied = {source.source_id for source in prompt.sources_used}
    yield _finish(
        trace, usage, decision.route, "refused" if output.blocked else "answered", output.clean_answer,
        citations=[] if output.blocked else [c for c in reply.citations if c in supplied],
        # An answer we could not verify still goes out, but a person is asked to look at it.
        needs_human=reply.needs_human or output.blocked or bool(grounding and not grounding.grounded),
        confidence=reply.confidence, sources=prompt.sources_used, grounding=grounding, schema_valid=True,
        first_try_valid=result.first_try_valid, attempts=len(result.attempts),
    )  # fmt: skip


def _generate(
    prompt: ComposedPrompt, settings: Settings, provider: Provider, trace: Trace, stream: bool
) -> Generator[Event | None, None, StructuredResult[SupportAnswer]]:
    llm_request = LLMRequest(messages=prompt.messages, params=DecodingParams.from_config(settings.decoding))
    extractor = AnswerExtractor()
    with trace.stage("llm", "app/llm/structured.py", "structured.repair_enabled") as stage:
        events = generate_structured_events(provider, llm_request, SupportAnswer, settings.structured, stream)
        while True:
            try:
                delta = next(events)
            except StopIteration as stop:
                result: StructuredResult[SupportAnswer] = stop.value
                break
            # Tokens are shown before they are validated. The final "result" event replaces them.
            yield Event(type="token", data={"raw": delta, "text": extractor.feed(delta)})
        stage.ms = round(sum(a.response.latency_ms for a in result.attempts), 2)
        stage.detail = {
            "provider": provider.name,
            "model": settings.llm.model,
            "decoding": settings.decoding.model_dump(),
            "attempts": [a.model_dump(mode="json") for a in result.attempts],
            "validated": result.value.model_dump() if result.value else None,
        }
    return result  # travels to the caller through `yield from`


def _call_tool(decision: RouteDecision, client_code: str | None, settings: Settings) -> ToolResult:
    db_path = settings.path(settings.app.db_path)
    ensure_seeded(db_path)
    tools = CourierTools(db_path, settings.app.as_of_date)
    if decision.route == Route.SQL_TRACKING and decision.tracking_code:
        return tools.get_package_status(decision.tracking_code, client_code)
    if decision.invoice_number:
        return tools.get_invoice(decision.invoice_number, client_code)
    if decision.client_code:
        return tools.get_client_balance(decision.client_code, client_code)
    raise ValueError(f"route {decision.route} needs a code")  # the router never lets this happen


def _trace_search(trace: Trace, found: SearchResult, settings: Settings) -> None:
    retriever = settings.rag.retriever
    with trace.stage("retrieve", "app/rag/retriever.py", "rag.retriever.mode") as stage:
        stage.ms = found.retrieve_ms
        stage.detail = {
            "mode": retriever.mode,
            "eligible": found.retrieval.eligible,
            "filtered_out": found.retrieval.filtered_out,
            "below_min_score": found.retrieval.below_min_score,
            "store": found.index_meta.get("store", "files"),
            "index": found.index_meta,
            "candidates": len(found.candidates),
        }
    with trace.stage("rerank", "app/rag/reranker.py", "rag.reranker.enabled") as stage:
        stage.ms = found.rerank_ms
        stage.detail = {
            "kind": found.reranker.kind,
            "note": found.reranker.note,
            "top_k": retriever.top_k,
            "selected": [_hit_row(hit) for hit in found.selected],
        }


def _hit_row(hit: Any) -> dict[str, Any]:
    row: dict[str, Any] = hit.model_dump(mode="json", exclude={"chunk"})
    chunk = hit.chunk
    row |= {
        "chunk_id": chunk.chunk_id,
        "section": chunk.section,
        "text": chunk.text,
        "rank_shift": hit.rank_shift,
    }
    return row


def _add_usage(usage: Usage, responses: list[LLMResponse]) -> None:
    for response in responses:
        usage.llm_calls += 1
        usage.prompt_tokens += response.prompt_tokens
        usage.completion_tokens += response.completion_tokens
        usage.llm_latency_ms = round(usage.llm_latency_ms + response.latency_ms, 2)
        if response.cost_usd is None or usage.cost_usd is None:
            usage.cost_usd = None
        else:
            usage.cost_usd += response.cost_usd


def _finish(trace: Trace, usage: Usage, route_: Route, status: Any, answer: str, **fields: Any) -> Event:
    result = ChatResult(
        trace_id=trace.trace_id, route=route_, status=status, answer=answer, usage=usage,
        latency_ms=trace.total_ms, trace=trace, **fields,
    )  # fmt: skip
    log.info(
        "request_done", route=route_.value, status=status, latency_ms=result.latency_ms, llm_calls=usage.llm_calls,
        prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens, needs_human=result.needs_human,
    )  # fmt: skip
    return Event(type="result", data=result.model_dump(mode="json"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Ask one question and see how it was answered.")
    parser.add_argument("query")
    parser.add_argument("--trace", action="store_true", help="print the full trace as JSON")
    parser.add_argument(
        "--set", action="append", default=[], metavar="KEY=VALUE", help="override a config value"
    )
    args = parser.parse_args()
    configure_logging("ERROR")
    try:
        result = run(
            ChatRequest(query=args.query), load_settings().with_overrides(parse_cli_overrides(args.set))
        )
    except LLMError as exc:
        sys.exit(f"The model call failed: {exc}")
    if args.trace:
        print(json.dumps(result.trace.model_dump(mode="json"), indent=2, ensure_ascii=False))
    print(result.answer)
    grounded = "n/a" if result.grounding is None else result.grounding.grounded
    print(
        f"\nroute={result.route.value} status={result.status} attempts={result.attempts} grounded={grounded} "
        f"needs_human={result.needs_human} tokens={result.usage.prompt_tokens}+{result.usage.completion_tokens} "
        f"latency={result.latency_ms:.0f}ms"
    )
    for stage in result.trace.stages:
        print(f"  {stage.name:<13}{stage.ms:>9.2f} ms   {stage.source}")


if __name__ == "__main__":
    main()
