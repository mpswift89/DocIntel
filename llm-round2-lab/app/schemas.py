"""Contracts shared between stages: routes, model output schemas and the final chat result.

Role: the model's output is an API response from an unreliable service; these models are its contract.
Production failure mode: the prompt describes one shape and the code expects another. Here the schema text in the
    prompt is generated from the same Pydantic class that validates the reply.
Interview talking point: "One Pydantic class drives the prompt, constrained decoding, validation and the API docs."
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.observability import Trace
from app.rag.citations import GroundingReport, Source


class Route(StrEnum):
    RAG_POLICY = "rag_policy"
    SQL_TRACKING = "sql_tracking"
    SQL_INVOICE = "sql_invoice"
    CLARIFY = "clarify"
    REFUSE = "refuse"


class SupportAnswer(BaseModel):
    """What the answering model must return."""

    # TRY CHANGING: remove extra="forbid" and replies with invented keys pass; or add a required field here and watch
    # first-try schema validity collapse until the prompt (generated from this class) teaches the model about it.
    model_config = ConfigDict(extra="forbid")

    reasoning: str = Field(default="", description="brief working notes, never shown to the customer")
    answer: str = Field(
        min_length=1, description="the reply to the customer, with inline [source id] citations"
    )
    citations: list[str] = Field(description="ids of the sources used")
    needs_human: bool = Field(description="true when a person must take over")
    confidence: float = Field(ge=0, le=1, description="0 to 1")


class RouteReply(BaseModel):
    """What the routing model must return."""

    model_config = ConfigDict(extra="forbid")

    route: Route
    confidence: float = Field(ge=0, le=1)


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class Usage(BaseModel):
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0  # None = the price of this model is not configured
    llm_latency_ms: float = 0.0


class ChatResult(BaseModel):
    trace_id: str
    route: Route
    status: Literal["answered", "clarify", "refused", "fallback"]
    answer: str
    citations: list[str] = []
    needs_human: bool = False
    confidence: float = 0.0
    sources: list[Source] = []
    grounding: GroundingReport | None = None
    schema_valid: bool | None = None  # None = no model call was needed
    first_try_valid: bool | None = None
    attempts: int = 0
    usage: Usage = Usage()
    latency_ms: float = 0.0
    trace: Trace


def describe_schema(model: type[BaseModel], exclude: frozenset[str] = frozenset()) -> str:
    """A compact, readable schema for the prompt: far fewer tokens than the full JSON Schema."""
    lines = []
    for name, prop in model.model_json_schema()["properties"].items():
        if name in exclude:
            continue
        lines.append(
            f'  "{name}": {_type_name(prop)}'
            + (f"  // {prop['description']}" if "description" in prop else "")
        )
    return "{\n" + "\n".join(lines) + "\n}"


def _type_name(prop: dict[str, Any]) -> str:
    if prop.get("type") == "array":
        return f"[{prop['items'].get('type', 'object')}]"
    return str(prop.get("type", "string"))
