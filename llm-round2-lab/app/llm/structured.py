"""Structured output: extract -> parse -> validate -> repair, with every attempt recorded.

Role: turn model text into a typed object, or fail in a controlled way.
Production failure mode: `json.loads(reply)` works in testing, then one reply in fifty has a trailing comma or a
    missing field and the request ends in a 500.
Interview talking point: "Constrained decoding guarantees the syntax, validation checks the values, and one repair
    round with the exact error fixes most of the rest. I track the first-try rate, because repairs double latency."
"""

from __future__ import annotations

import json
import re
from collections.abc import Generator
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import StructuredCfg
from app.llm.provider import LLMRequest, LLMResponse, Message, Provider
from app.schemas import describe_schema

T = TypeVar("T", bound=BaseModel)
Outcome = Literal["ok", "parse_error", "validation_error"]


class Attempt(BaseModel):
    number: int
    raw: str
    outcome: Outcome
    error: str = ""
    response: LLMResponse


class StructuredResult(BaseModel, Generic[T]):
    value: T | None  # None = every attempt failed; the caller must have a fallback
    attempts: list[Attempt]

    @property
    def first_try_valid(self) -> bool:
        return self.attempts[0].outcome == "ok"


def extract_json(text: str) -> str:
    """Remove a Markdown fence or surrounding chatter by cutting out the outermost {...}."""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced[1]
    start, end = text.find("{"), text.rfind("}")
    # TRY CHANGING: `return text` right away. Correct JSON wrapped in "Here is the reply:" now costs a repair call.
    return text[start : end + 1] if 0 <= start < end else text


def parse_and_validate(raw: str, schema: type[T]) -> tuple[T | None, Outcome, str]:
    """Return (value, outcome, error). The error is written for the model: short, specific and with the field path."""
    try:
        data = json.loads(extract_json(raw))
    except json.JSONDecodeError as exc:
        return None, "parse_error", f"Not valid JSON: {exc.msg} at character {exc.pos}."
    try:
        return schema.model_validate(data), "ok", ""
    except ValidationError as exc:
        problems = [f"{'.'.join(str(p) for p in e['loc']) or 'root'}: {e['msg']}" for e in exc.errors()]
        return None, "validation_error", "; ".join(problems)


def repair_message(error: str, schema: type[BaseModel]) -> str:
    # TRY CHANGING: delete `{error}` from the text. The model learns that it failed, but not why.
    return (
        f"Your previous reply was rejected: {error}\n"
        f"Reply again with only one JSON object of this shape:\n{describe_schema(schema)}"
    )


def generate_structured_events(
    provider: Provider, request: LLMRequest, schema: type[T], cfg: StructuredCfg, stream_first: bool = False
) -> Generator[str, None, StructuredResult[T]]:
    """Yields text deltas of the first attempt when `stream_first` is set; returns the final result."""
    request = request.model_copy(update={"json_schema": schema.model_json_schema()})
    # TRY CHANGING: set `rounds = 1` (or structured.repair_enabled: false). Every malformed reply now reaches the
    # customer as the "a person will take over" fallback. (Lab 6)
    rounds = 1 + (cfg.max_repairs if cfg.repair_enabled else 0)
    attempts: list[Attempt] = []
    for number in range(1, rounds + 1):
        if stream_first and number == 1:
            response = yield from _stream(provider, request)
        else:
            response = provider.complete(request)
        value, outcome, error = parse_and_validate(response.text, schema)
        if outcome != "ok" and response.finish_reason == "length":
            error += " The reply was cut off by the token limit; make it shorter."
        attempts.append(
            Attempt(number=number, raw=response.text, outcome=outcome, error=error, response=response)
        )
        if value is not None:
            return StructuredResult[T](value=value, attempts=attempts)
        # Show the model its own reply and the exact error, as a continuation of the same conversation.
        follow_up = [
            Message(role="assistant", content=response.text or "(empty reply)"),
            Message(role="user", content=repair_message(error, schema)),
        ]
        request = request.model_copy(update={"messages": [*request.messages, *follow_up]})
    return StructuredResult[T](value=None, attempts=attempts)


def generate_structured(
    provider: Provider, request: LLMRequest, schema: type[T], cfg: StructuredCfg
) -> StructuredResult[T]:
    events = generate_structured_events(provider, request, schema, cfg)
    while True:
        try:
            next(events)
        except StopIteration as stop:
            result: StructuredResult[T] = stop.value
            return result


def _stream(provider: Provider, request: LLMRequest) -> Generator[str, None, LLMResponse]:
    final: LLMResponse | None = None
    for item in provider.stream(request):
        if isinstance(item, LLMResponse):
            final = item
        else:
            yield item
    if final is None:
        raise RuntimeError(f"{provider.name} ended a stream without a final response")
    return final


class AnswerExtractor:
    """Pull the growing value of "answer" out of partial JSON, so a JSON reply can still stream as text."""

    def __init__(self) -> None:
        self._buffer = ""
        self._sent = 0

    def feed(self, delta: str) -> str:
        self._buffer += delta
        match = re.search(r'"answer"\s*:\s*"((?:[^"\\]|\\.)*)', self._buffer, re.DOTALL)
        if not match:
            return ""
        partial = re.sub(r"\\u[0-9a-fA-F]{0,3}$", "", match[1])  # an escape may be cut in half
        try:
            text: str = json.loads(f'"{partial}"', strict=False)
        except json.JSONDecodeError:
            return ""
        fresh, self._sent = text[self._sent :], max(self._sent, len(text))
        return fresh
