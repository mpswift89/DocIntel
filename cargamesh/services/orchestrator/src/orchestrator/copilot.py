"""Ops Copilot — a Google ADK multi-agent system over the same MCP servers the pipeline uses.

    ops_copilot (coordinator, LlmAgent)
      ├── crm_analyst     -> McpToolset(mcp-crm-read)   packages, clients, holds, stats
      └── customs_expert  -> McpToolset(mcp-tariff-kb)  classification, duties, DR courier rules

Models: Ollama via LiteLLM locally (LLM_PROFILE=local-ollama*), Gemini on Vertex AI on GCP. With the
zero-cost `local-rules` profile there is no LLM, so a deterministic intent router answers instead by
calling the same MCP tools (the UI streams identical event shapes either way).
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from cargamesh_common.auth import outbound_auth_headers
from cargamesh_common.settings import Settings, get_settings

from .gateway import ToolGateway

log = logging.getLogger(__name__)

ROOT_INSTRUCTION = """You are CargaMesh Ops Copilot for a Dominican Republic courier (tenant_id: {tenant_id}).
Answer operations questions concisely, in the user's language (Spanish or English).
Delegate: package/client/hold/billing questions -> crm_analyst; customs, tariff, duty and policy questions ->
customs_expert. Always pass tenant_id="{tenant_id}" to tools. Never invent tracking numbers or amounts."""
CRM_INSTRUCTION = """You read the courier CRM (read-only) for tenant_id "{tenant_id}". Use the tools; cite tracking
numbers, casilleros and amounts exactly as returned. Summarize lists (top 10)."""
KB_INSTRUCTION = """You are the customs expert. Use classify_item, quote_duties and search_tariff_kb. State that the
rule set is synthetic/illustrative when giving amounts. Cite policy ids you used."""


class OpsCopilot:
    def __init__(self, gateway: ToolGateway, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self.gateway = gateway
        profile = self.s.llm_profile_name
        self.mode = "adk" if (profile.startswith("local-ollama") or profile == "gcp-vertex") and self.s.mcp_transport == "http" else "rules"
        self._runner = None
        self.model_name = ""

    def _build(self):
        from google.adk.agents import LlmAgent
        from google.adk.runners import InMemoryRunner
        from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
        from google.adk.tools.mcp_tool.mcp_toolset import McpToolset

        if self.s.app_env == "gcp" or self.s.llm_profile_name == "gcp-vertex":
            os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
            os.environ.setdefault("GOOGLE_CLOUD_PROJECT", self.s.gcp_project)
            os.environ.setdefault("GOOGLE_CLOUD_LOCATION", self.s.gcp_region)
            model: Any = self.s.vertex_model_fast
            self.model_name = f"vertex:{model}"
        else:
            from google.adk.models.lite_llm import LiteLlm

            model = LiteLlm(model=f"ollama_chat/{self.s.ollama_model}", api_base=self.s.ollama_url)
            self.model_name = f"ollama:{self.s.ollama_model}"

        def toolset(url: str, allowed: list[str]) -> McpToolset:
            return McpToolset(connection_params=StreamableHTTPConnectionParams(url=url, headers=outbound_auth_headers(url)),
                              tool_filter=allowed)

        crm = LlmAgent(name="crm_analyst", model=model, instruction=CRM_INSTRUCTION,
                       description="Reads packages, clients, pre-alerts, holds and stats from the courier CRM.",
                       tools=[toolset(self.s.mcp_crm_read_url, ["get_package", "list_packages", "get_client_by_casillero",
                                                                "search_clients", "find_prealert", "get_ops_stats",
                                                                "find_related_shipments"])])
        kb = LlmAgent(name="customs_expert", model=model, instruction=KB_INSTRUCTION,
                      description="DR customs: tariff classification, duty quotes, de minimis, restricted items.",
                      tools=[toolset(self.s.mcp_tariff_kb_url, ["classify_item", "quote_duties", "search_tariff_kb",
                                                                "get_rules_summary"])])
        root = LlmAgent(name="ops_copilot", model=model, instruction=ROOT_INSTRUCTION,
                        description="Coordinator for courier operations questions.", sub_agents=[crm, kb])
        self._runner = InMemoryRunner(agent=root, app_name="cargamesh-copilot")

    def describe(self) -> dict[str, Any]:
        return {"mode": self.mode, "framework": "google-adk" if self.mode == "adk" else "deterministic-intents",
                "model": self.model_name or ("n/a" if self.mode == "rules" else "lazy"),
                "agents": ["ops_copilot", "crm_analyst", "customs_expert"]}

    async def chat(self, tenant_id: str, message: str, session_id: str | None = None) -> AsyncIterator[dict[str, Any]]:
        if self.mode == "adk":
            async for ev in self._chat_adk(tenant_id, message, session_id):
                yield ev
        else:
            async for ev in self._chat_rules(tenant_id, message):
                yield ev

    async def _chat_adk(self, tenant_id: str, message: str, session_id: str | None) -> AsyncIterator[dict[str, Any]]:
        from google.genai import types

        if self._runner is None:
            self._build()
        runner = self._runner
        user_id = f"ops:{tenant_id}"
        sid = session_id or uuid.uuid4().hex
        svc = runner.session_service
        if await svc.get_session(app_name=runner.app_name, user_id=user_id, session_id=sid) is None:
            await svc.create_session(app_name=runner.app_name, user_id=user_id, session_id=sid, state={"tenant_id": tenant_id})
        yield {"type": "session", "session_id": sid, "model": self.model_name}
        content = types.Content(role="user", parts=[types.Part(text=message)])
        try:
            async for event in runner.run_async(user_id=user_id, session_id=sid, new_message=content):
                for part in (event.content.parts if event.content and event.content.parts else []):
                    if part.function_call:
                        yield {"type": "tool_call", "agent": event.author, "tool": part.function_call.name,
                               "args": dict(part.function_call.args or {})}
                    elif part.function_response:
                        yield {"type": "tool_result", "agent": event.author, "tool": part.function_response.name}
                    elif part.text and not getattr(part, "thought", False):
                        yield {"type": "text", "agent": event.author, "text": part.text, "final": event.is_final_response()}
        except Exception as exc:  # model/tool failure surfaces to the UI, never a 500 mid-stream
            log.exception("copilot failed")
            yield {"type": "error", "error": f"{type(exc).__name__}: {exc}"}
        yield {"type": "done"}

    async def _chat_rules(self, tenant_id: str, message: str) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "session", "session_id": "rules", "model": "deterministic-intents (LLM_PROFILE=local-rules)"}
        m = message.lower()

        async def call(server: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
            return await self.gateway.call(server, tool, args)

        tracking = re.search(r"\b(1Z[0-9A-Z]{16}|TBA\d{12}|9\d{21}|\d{12}|\d{15}|\d{10})\b", message.upper())
        casillero = re.search(r"\b([A-Z]{2})-?(\d{5})\b", message.upper())
        try:
            if tracking:
                t = tracking.group(1)
                yield {"type": "tool_call", "agent": "crm_analyst", "tool": "get_package", "args": {"tracking": t}}
                pkg = await call("crm_read", "get_package", {"tenant_id": tenant_id, "tracking": t})
                if not pkg.get("found"):
                    text = f"No encuentro el paquete {t} en el CRM."
                else:
                    p = pkg["package"]
                    text = (f"Paquete {p['tracking']} ({p['carrier']}) — estado **{p['status']}**"
                            + (f", retenido por `{p['hold_reason']}`" if p.get("hold_reason") else "")
                            + f". Casillero {p.get('casillero') or 'n/a'}; valor aduana {p.get('customs_value_usd') or '—'}; "
                              f"facturado US${p.get('billing_total_usd') or 0:,.2f}.")
            elif casillero:
                cas = f"{casillero.group(1)}-{casillero.group(2)}"
                yield {"type": "tool_call", "agent": "crm_analyst", "tool": "get_client_by_casillero", "args": {"casillero": cas}}
                c = await call("crm_read", "get_client_by_casillero", {"tenant_id": tenant_id, "casillero": cas})
                if not c.get("found"):
                    text = f"No existe el casillero {cas}."
                else:
                    yield {"type": "tool_call", "agent": "crm_analyst", "tool": "list_packages", "args": {"client_id": c["client"]["id"]}}
                    pk = await call("crm_read", "list_packages", {"tenant_id": tenant_id, "client_id": c["client"]["id"], "limit": 10})
                    rows = "\n".join(f"- {p['tracking']} · {p['status']} · {p['description'][:40]}" for p in pk["items"])
                    text = f"{c['client']['name']} ({cas}, {c['client']['tier']}): {pk['count']} paquete(s)\n{rows}"
            elif any(w in m for w in ("hold", "retenid", "detenid")):
                yield {"type": "tool_call", "agent": "crm_analyst", "tool": "list_packages", "args": {"status": "on_hold"}}
                pk = await call("crm_read", "list_packages", {"tenant_id": tenant_id, "status": "on_hold", "limit": 15})
                rows = "\n".join(f"- {p['tracking']} · {p['hold_reason']} · {p.get('casillero') or 'sin casillero'}" for p in pk["items"])
                text = f"{pk['count']} paquete(s) retenidos (más recientes):\n{rows}"
            elif any(w in m for w in ("stat", "resumen", "summary", "cuantos", "cuántos", "how many")):
                yield {"type": "tool_call", "agent": "crm_analyst", "tool": "get_ops_stats", "args": {}}
                st = await call("crm_read", "get_ops_stats", {"tenant_id": tenant_id})
                text = (f"Últimas 24h: {st['received_24h']} recibidos, {st['invoices_24h']} facturas "
                        f"(US${st['billed_usd_24h']:,.2f}). Por estado: "
                        + ", ".join(f"{k}={v}" for k, v in st["by_status"].items()))
            elif any(w in m for w in ("clasific", "classify", "hs code", "arancel de", "tariff for")):
                item = re.sub(r"(?i).*?(clasifica(r)?|classify|hs code( for)?|arancel de|tariff for)\s*", "", message).strip() or message
                yield {"type": "tool_call", "agent": "customs_expert", "tool": "classify_item", "args": {"description": item}}
                r = await call("tariff_kb", "classify_item", {"description": item, "k": 3})
                b = r["best"]
                text = (f"'{item}' → **{b['name_es']}** (HS {b['hs_code']}), arancel {b['arancel']:.0%}"
                        + (f", ISC {b['isc']:.0%}" if b["isc"] else "") + f", restricción: {b['restriction']}"
                        + f" — confianza {b['confidence']:.2f}.")
            else:
                yield {"type": "tool_call", "agent": "customs_expert", "tool": "search_tariff_kb", "args": {"query": message}}
                r = await call("tariff_kb", "search_tariff_kb", {"query": message, "k": 2})
                hit = r["hits"][0] if r["hits"] else None
                text = (f"Según **{hit['title']}** [{hit['id']}]:\n\n{hit['text'][:700]}" if hit
                        else "No encontré información relevante.")
            yield {"type": "text", "agent": "ops_copilot", "text": text, "final": True}
        except Exception as exc:
            yield {"type": "error", "error": str(exc)}
        yield {"type": "done"}
