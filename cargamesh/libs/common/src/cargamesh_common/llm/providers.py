from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from ..invoices import parse_invoice_text
from .base import BaseLLMProvider, LLMRequest, LLMResponse, ProviderError

# Indicative public list prices (USD per 1M tokens), used only for cost reporting.
PRICES = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.0),
}


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ProviderError("no JSON object in model output")
    return json.loads(text[start : end + 1])


class RulesProvider(BaseLLMProvider):
    """Deterministic implementations of every routed task: free, instant, reproducible."""

    name = "rules"

    async def generate(self, req: LLMRequest, model: str = "rules-v1") -> LLMResponse:
        t0 = time.perf_counter()
        handler = getattr(self, f"_task_{req.task}", None)
        if handler is None:
            raise ProviderError(f"rules provider has no implementation for task {req.task!r}")
        data = handler(req)
        return LLMResponse(
            task=req.task,
            text=data.get("text", "") if isinstance(data, dict) else "",
            data=data,
            provider=self.name,
            model=model,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    @staticmethod
    def _task_extract_invoice(req: LLMRequest) -> dict[str, Any]:
        parsed = parse_invoice_text(req.context.get("invoice_text", ""))
        return parsed.model_dump()

    @staticmethod
    def _task_classify_item(req: LLMRequest) -> dict[str, Any]:
        candidates = req.context.get("candidates") or []
        if not candidates:
            return {"category": "general", "confidence": 0.2, "rationale": "no retrieval candidates"}
        top = candidates[0]
        return {
            "category": top["category"],
            "confidence": float(top.get("confidence", 0.5)),
            "rationale": f"top hybrid-retrieval match ({', '.join(top.get('matched', [])[:4]) or 'semantic'})",
        }

    @staticmethod
    def _task_draft_notification(req: LLMRequest) -> dict[str, Any]:
        c = req.context
        name = (c.get("client_name") or "cliente").split(" ")[0].title()
        tracking = c.get("tracking", "")
        kind = c.get("kind")
        if kind == "no_invoice":
            text = (
                f"Hola {name}, recibimos en Miami tu paquete {tracking}. Su valor supera el mínimo exento, "
                "por lo que necesitamos la factura comercial para liberarlo. Súbela en tu casillero "
                "virtual o responde este mensaje con el PDF. ¡Gracias!"
            )
        elif kind == "hold":
            text = (
                f"Hola {name}, tu paquete {tracking} está retenido ({c.get('reason_es', 'revisión')}). "
                "Nuestro equipo de cumplimiento te contactará con los próximos pasos."
            )
        elif kind == "billed":
            text = (
                f"Hola {name}, tu paquete {tracking} ya fue procesado. Total a pagar: US${c.get('total_usd', 0):,.2f} "
                f"(RD${c.get('total_dop', 0):,.2f}). Te avisaremos cuando llegue a Santo Domingo."
            )
        else:
            text = f"Hola {name}, hay una actualización de tu paquete {tracking}."
        return {"text": text, "language": "es-DO"}

    @staticmethod
    def _task_triage_summary(req: LLMRequest) -> dict[str, Any]:
        reasons = req.context.get("review_reasons", [])
        facts = req.context.get("facts", {})
        lines = [f"- {r.replace('_', ' ')}" for r in reasons]
        text = "Needs human review:\n" + "\n".join(lines)
        if facts:
            text += "\nKey facts: " + ", ".join(f"{k}={v}" for k, v in facts.items())
        return {"text": text}


class OllamaProvider(BaseLLMProvider):
    name = "ollama"

    def __init__(self, url: str, timeout: float = 120.0) -> None:
        self.url, self.timeout = url.rstrip("/"), timeout

    async def generate(self, req: LLMRequest, model: str) -> LLMResponse:
        t0 = time.perf_counter()
        messages = []
        if req.system:
            messages.append({"role": "system", "content": req.system})
        messages.append({"role": "user", "content": req.prompt})
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": {"temperature": req.temperature, "num_predict": req.max_tokens},
        }
        if req.json_schema:
            body["format"] = req.json_schema
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(f"{self.url}/api/chat", json=body)
                resp.raise_for_status()
                payload = resp.json()
        except httpx.HTTPError as exc:
            raise ProviderError(f"ollama: {exc}") from exc
        text = payload.get("message", {}).get("content", "")
        data = extract_json(text) if req.json_schema else None
        return LLMResponse(
            task=req.task,
            text=text,
            data=data,
            provider=self.name,
            model=model,
            tokens_in=payload.get("prompt_eval_count") or estimate_tokens(req.prompt),
            tokens_out=payload.get("eval_count") or estimate_tokens(text),
            cost_usd=0.0,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )


class VertexGeminiProvider(BaseLLMProvider):
    name = "vertex"

    def __init__(self, project: str, region: str) -> None:
        from google import genai  # lazy: only on GCP

        self._genai = genai
        self._client = genai.Client(vertexai=True, project=project, location=region)

    async def generate(self, req: LLMRequest, model: str) -> LLMResponse:
        from google.genai import types

        t0 = time.perf_counter()
        config = types.GenerateContentConfig(
            system_instruction=req.system or None,
            temperature=req.temperature,
            max_output_tokens=req.max_tokens,
            response_mime_type="application/json" if req.json_schema else None,
            response_json_schema=req.json_schema,
        )
        try:
            resp = await self._client.aio.models.generate_content(model=model, contents=req.prompt, config=config)
        except Exception as exc:  # google.api_core / genai errors
            raise ProviderError(f"vertex: {exc}") from exc
        text = resp.text or ""
        usage = resp.usage_metadata
        tin = getattr(usage, "prompt_token_count", None) or estimate_tokens(req.prompt)
        tout = getattr(usage, "candidates_token_count", None) or estimate_tokens(text)
        pin, pout = PRICES.get(model, (0.0, 0.0))
        return LLMResponse(
            task=req.task,
            text=text,
            data=extract_json(text) if req.json_schema else None,
            provider=self.name,
            model=model,
            tokens_in=tin,
            tokens_out=tout,
            cost_usd=round(tin / 1e6 * pin + tout / 1e6 * pout, 6),
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )
