"""Helpers shared by the three MCP servers (they all depend on the `mcp` SDK; this lib does not)."""

from __future__ import annotations

import os
from typing import Any

from .auth import ServiceAuthMiddleware
from .settings import get_settings


def build_http_app(server: Any) -> Any:
    """Streamable HTTP app: stateless + JSON responses so any replica can serve any request
    (Cloud Run autoscaling), wrapped with service-token auth and DNS-rebinding protection."""
    from mcp.server.transport_security import TransportSecuritySettings

    settings = get_settings()
    extra = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=settings.app_env != "gcp",
        allowed_hosts=["127.0.0.1", "localhost", "127.0.0.1:*", "localhost:*", *extra],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*"],
    )
    app = server.streamable_http_app(
        stateless_http=True, json_response=True, transport_security=security, host="0.0.0.0"
    )
    return ServiceAuthMiddleware(app)


def serve(app: Any, default_port: int) -> None:
    import uvicorn

    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", default_port)),
                log_level="warning")
