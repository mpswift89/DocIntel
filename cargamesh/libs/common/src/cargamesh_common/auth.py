"""Service-to-service auth.

local, server: static bearer token (SERVICE_TOKEN from the secret provider), checked by ServiceAuthMiddleware.
gcp  : callers attach a Google-signed ID token for the target Cloud Run URL (audience); Cloud Run's
       IAM invoker check validates it before the request reaches the container, so the middleware
       only enforces the static token outside GCP.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Iterable

from .secrets import get_secret_provider
from .settings import get_settings


def service_token() -> str:
    return get_secret_provider().get_or(get_settings().service_token_secret, "")


_ID_TOKENS: dict[str, tuple[str, float]] = {}


def cloud_run_id_token(audience: str) -> str:
    """Google-signed ID token for a Cloud Run URL, cached ~45 min (tokens live 1 h). Blocking: call off-loop."""
    import time

    cached = _ID_TOKENS.get(audience)
    if cached and cached[1] > time.time():
        return cached[0]
    import google.auth.transport.requests
    import google.oauth2.id_token

    token = google.oauth2.id_token.fetch_id_token(google.auth.transport.requests.Request(), audience)
    _ID_TOKENS[audience] = (token, time.time() + 45 * 60)
    return token


def outbound_auth_headers(audience: str) -> dict[str, str]:
    settings = get_settings()
    if settings.app_env == "gcp":
        import google.auth.transport.requests
        import google.oauth2.id_token

        req = google.auth.transport.requests.Request()
        aud = audience.split("/mcp")[0]
        return {"Authorization": f"Bearer {google.oauth2.id_token.fetch_id_token(req, aud)}"}
    return {"Authorization": f"Bearer {service_token()}"}


def orchestrator_headers(audience: str) -> dict[str, str]:
    """CRM → orchestrator. The orchestrator checks X-Service-Token itself, because its URL is also open to browsers
    (dashboard sign-in), so Cloud Run IAM alone cannot protect it."""
    return {**outbound_auth_headers(audience), "X-Service-Token": service_token()}


class ServiceAuthMiddleware:
    """Pure ASGI middleware (keeps streaming responses intact)."""

    def __init__(self, app, exempt: Iterable[str] = ("/healthz", "/readyz")) -> None:
        self.app = app
        self.exempt = tuple(exempt)
        self.enabled = get_settings().app_env != "gcp"
        self.token = service_token()
        if self.enabled and not self.token:
            raise RuntimeError("SERVICE_TOKEN is required")  # an empty token would match an empty header

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.enabled or scope["path"].startswith(self.exempt):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode()
        if auth.startswith("Bearer ") and hmac.compare_digest(auth[7:], self.token):
            return await self.app(scope, receive, send)
        body = json.dumps({"detail": "missing or invalid service token"}).encode()
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def verify_pubsub_push(authorization: str | None) -> tuple[bool, str]:
    """Pub/Sub push endpoints are reachable on the orchestrator's URL, so on GCP every push must carry a
    Google-signed OIDC token for our audience, minted for the configured push service account."""
    settings = get_settings()
    if settings.app_env == "local":
        return True, "local"
    if settings.app_env == "server":
        return False, "Pub/Sub is not used in this installation"
    if not authorization or not authorization.startswith("Bearer "):
        return False, "missing bearer token"
    if not settings.pubsub_push_audience or not settings.pubsub_push_service_account:
        return False, "PUBSUB_PUSH_AUDIENCE / PUBSUB_PUSH_SERVICE_ACCOUNT not configured"
    import google.auth.transport.requests
    import google.oauth2.id_token

    try:
        claims = google.oauth2.id_token.verify_oauth2_token(
            authorization[7:], google.auth.transport.requests.Request(), audience=settings.pubsub_push_audience)
    except ValueError as exc:
        return False, f"invalid token: {exc}"
    if not claims.get("email_verified") or claims.get("email") != settings.pubsub_push_service_account:
        return False, "token not issued for the push service account"
    return True, "ok"
