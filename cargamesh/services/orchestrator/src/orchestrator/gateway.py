"""ToolGateway: the orchestrator's only route to the outside world (three MCP servers).

* http      : Streamable HTTP to the standalone MCP servers (local processes, containers or Cloud Run),
              with service-token / Google ID-token auth headers.
* inprocess : the same MCPServer objects mounted in-process (hermetic tests and evals).
Every call is timed and reported to an observer so it shows up in the run trajectory.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any

from cargamesh_common.auth import outbound_auth_headers
from cargamesh_common.settings import Settings, get_settings
from mcp import Client

log = logging.getLogger(__name__)
SERVERS = ("crm_read", "crm_write", "tariff_kb")
Observer = Callable[[dict[str, Any]], None]


class ToolError(Exception):
    pass


def _result_payload(result: Any) -> dict[str, Any]:
    if result.is_error:
        text = " ".join(getattr(c, "text", "") for c in result.content)
        raise ToolError(text or "tool returned an error")
    data = result.structured_content
    if isinstance(data, dict) and set(data) == {"result"} and not isinstance(data["result"], dict | list):
        data = data["result"]
    if data is None:  # fall back to JSON text content
        text = "".join(getattr(c, "text", "") for c in result.content)
        data = json.loads(text) if text else {}
    return data


class _Connection:
    def __init__(self, name: str, target: Any, max_age_s: float | None) -> None:
        self.name, self.target, self.max_age_s = name, target, max_age_s
        self.client: Client | None = None
        self.opened_at = 0.0
        self.lock = asyncio.Lock()

    def _make(self) -> Client:
        if isinstance(self.target, str):
            import httpx2
            from mcp.client.streamable_http import streamable_http_client

            http = httpx2.AsyncClient(headers=outbound_auth_headers(self.target), timeout=httpx2.Timeout(60.0))
            return Client(streamable_http_client(self.target, http_client=http), read_timeout_seconds=120)
        return Client(self.target, read_timeout_seconds=120)

    async def get(self) -> Client:
        stale = self.max_age_s is not None and time.monotonic() - self.opened_at > self.max_age_s
        if self.client is not None and not stale:
            return self.client
        async with self.lock:
            if self.client is None or stale:
                await self.close()
                client = self._make()
                await client.__aenter__()
                self.client, self.opened_at = client, time.monotonic()
        return self.client

    async def close(self) -> None:
        if self.client is not None:
            client, self.client = self.client, None
            try:
                await client.__aexit__(None, None, None)
            except Exception as exc:  # pragma: no cover - best effort
                log.debug("closing MCP client %s: %s", self.name, exc)


class ToolGateway:
    def __init__(self, targets: dict[str, Any], *, max_age_s: float | None = None) -> None:
        self._conns = {name: _Connection(name, target, max_age_s) for name, target in targets.items()}
        self.observers: list[Observer] = []

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> ToolGateway:
        s = settings or get_settings()
        targets = {"crm_read": s.mcp_crm_read_url, "crm_write": s.mcp_crm_write_url, "tariff_kb": s.mcp_tariff_kb_url}
        return cls(targets, max_age_s=2700 if s.app_env == "gcp" else None)  # ID tokens last 1h

    async def call(self, server: str, tool: str, args: dict[str, Any], *, observer: Observer | None = None) -> dict[str, Any]:
        conn = self._conns[server]
        t0 = time.perf_counter()
        ok, code, error = True, None, None
        try:
            for attempt in (1, 2):
                try:
                    client = await conn.get()
                    data = _result_payload(await client.call_tool(tool, args))
                    break
                except ToolError:
                    raise
                except Exception as exc:  # transport failure: reconnect once
                    await conn.close()
                    if attempt == 2:
                        raise ToolError(f"{server}.{tool} unreachable: {exc}") from exc
            if isinstance(data, dict) and data.get("ok") is False:
                ok, code, error = False, data.get("code"), data.get("error") or data.get("detail")
            return data
        except ToolError as exc:
            ok, code, error = False, "tool_error", str(exc)
            raise
        finally:
            record = {"server": server, "tool": tool, "args": _summarize(args), "ok": ok, "code": code,
                      "error": error, "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
            for obs in [*self.observers, *([observer] if observer else [])]:
                obs(record)

    async def list_tools(self) -> dict[str, list[str]]:
        out = {}
        for name, conn in self._conns.items():
            try:
                client = await conn.get()
                out[name] = [t.name for t in (await client.list_tools()).tools]
            except Exception as exc:
                out[name] = [f"<unreachable: {exc}>"]
        return out

    async def aclose(self) -> None:
        for conn in self._conns.values():
            await conn.close()


def _summarize(args: dict[str, Any]) -> dict[str, Any]:
    """Keep trajectories readable: truncate long strings, drop approval tokens."""
    out: dict[str, Any] = {}
    for k, v in args.items():
        if k == "approval_token":
            out[k] = "<redacted>" if v else None
        elif isinstance(v, str) and len(v) > 160:
            out[k] = v[:157] + "..."
        elif isinstance(v, dict):
            out[k] = {kk: (vv if not isinstance(vv, str | list | dict) or len(str(vv)) < 120 else "…") for kk, vv in v.items()}
        else:
            out[k] = v
    return out
