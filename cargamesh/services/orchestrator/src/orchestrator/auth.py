"""Who is calling the orchestrator.

- **service**: the CRM server (and scripts), with `X-Service-Token: <SERVICE_TOKEN>` or the same token as a Bearer.
  It acts on any tenant.
- **user**: staff signed in on the web dashboard with their CRM account. The browser holds the CRM session in an
  HttpOnly cookie, so page scripts can never read it. The CRM server stays the only place that knows users, roles and
  lockouts: every session is checked there and cached for a few seconds.

Every /v1 route needs a caller. Users are pinned to their tenant: another tenant's data answers 404.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from dataclasses import dataclass, field
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from cargamesh_common.auth import cloud_run_id_token, service_token
from cargamesh_common.settings import Settings
from fastapi import Depends, HTTPException
from starlette.requests import HTTPConnection

COOKIE = "cargamesh_session"
CSRF_HEADER = "x-cargamesh-request"  # browsers cannot add a custom header to a cross-site form or link
CACHE_S = 15
LOOPBACK = ("127.0.0.1", "::1")


@dataclass(frozen=True)
class Caller:
    kind: str  # service | user
    name: str
    tenant_id: str | None = None  # None: any tenant (service)
    permissions: frozenset[str] = field(default_factory=frozenset)
    token: str = field(default="", repr=False)

    def can(self, permission: str) -> bool:
        return self.kind == "service" or permission in self.permissions

    def require(self, permission: str) -> Caller:
        if not self.can(permission):
            raise HTTPException(403, f"your role lacks '{permission}'")
        return self

    def scope(self, tenant_id: str | None) -> str | None:
        """The tenant to filter by. Users always get their own, and asking for another one is refused."""
        if self.tenant_id and tenant_id and tenant_id != self.tenant_id:
            raise HTTPException(403, "your account belongs to another tenant")
        return self.tenant_id or tenant_id

    def owns(self, tenant_id: str | None) -> bool:
        return self.tenant_id is None or self.tenant_id == tenant_id


class CrmSessions:
    """Sign-in and session checks, delegated to the CRM server."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http = httpx.AsyncClient(base_url=settings.crm_api_url.rstrip("/"), timeout=10, transport=transport)
        # Private crm-api on Cloud Run: IAM reads this header and leaves Authorization to the CRM.
        self._iam = settings.crm_api_url.rstrip("/") if settings.app_env == "gcp" and transport is None else ""
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    async def call(self, method: str, path: str, *, token: str = "", json: Any = None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if self._iam.startswith("https://"):
            iam_token = await asyncio.to_thread(cloud_run_id_token, self._iam)
            headers["X-Serverless-Authorization"] = f"Bearer {iam_token}"
        try:
            r = await self.http.request(method, path, json=json, headers=headers)
        except httpx.HTTPError:
            raise HTTPException(503, "the CRM server is not reachable") from None
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", "")
            except ValueError:
                detail = ""
            raise HTTPException(r.status_code if r.status_code < 500 else 502, detail or "sign-in refused")
        return r.json()

    async def me(self, token: str, *, fresh: bool = False) -> dict[str, Any]:
        key = hashlib.sha256(token.encode()).hexdigest()
        hit = self._cache.get(key)
        if hit and hit[0] > time.monotonic() and not fresh:
            return hit[1]
        self._cache.pop(key, None)
        body = await self.call("GET", "/v1/auth/me", token=token)
        if len(self._cache) > 5000:
            self._cache.clear()
        self._cache[key] = (time.monotonic() + CACHE_S, body)
        return body

    def forget(self, token: str) -> None:
        self._cache.pop(hashlib.sha256(token.encode()).hexdigest(), None)

    async def aclose(self) -> None:
        await self.http.aclose()


def same_site(conn: HTTPConnection) -> bool:
    """Browsers send the page's Origin with a WebSocket but no custom header, so compare it with our own host."""
    origin = urlsplit(conn.headers.get("origin", "")).hostname
    host = conn.headers.get("x-forwarded-host") or conn.headers.get("host", "")
    return origin is None or origin == urlsplit(f"//{host}").hostname or {origin} <= {"localhost", *LOOPBACK}


async def identify(conn: HTTPConnection) -> Caller:
    """Resolve the caller of an HTTP request or a WebSocket, or raise 401 / 403."""
    header = conn.headers.get("authorization", "")
    bearer = header[7:].strip() if header[:7].lower() == "bearer " else ""
    expected = service_token()
    for candidate in (conn.headers.get("x-service-token", ""), bearer):
        if expected and candidate and hmac.compare_digest(candidate.encode(), expected.encode()):
            return Caller("service", "service")
    token = bearer if bearer.startswith("cms_") else ""
    if not token and (token := conn.cookies.get(COOKIE, "")):
        method = conn.scope.get("method", "GET")
        if method not in ("GET", "HEAD") and CSRF_HEADER not in conn.headers:
            raise HTTPException(403, f"missing {CSRF_HEADER} header")
        if conn.scope["type"] == "websocket" and not same_site(conn):
            raise HTTPException(403, "cross-site WebSocket")
    if not token.startswith("cms_"):
        raise HTTPException(401, "sign in first")
    me = await conn.app.state.sessions.me(token)
    return Caller("user", me["user"]["email"], me["tenant"]["id"], frozenset(me["permissions"]), token)


async def still_signed_in(conn: HTTPConnection, who: Caller) -> bool:
    """Long-lived streams call this now and then, so a disabled user does not keep watching."""
    if who.kind == "service":
        return True
    try:
        await conn.app.state.sessions.me(who.token, fresh=True)
        return True
    except HTTPException as exc:
        return exc.status_code >= 500  # the CRM being down is not a sign-out


def may_use_local_sign_in(conn: HTTPConnection, settings: Settings) -> bool:
    """Passwordless sign-in: development only, and only from this machine."""
    return (settings.app_env == "local" and settings.crm_local_autologin and conn.client is not None
            and conn.client.host in LOOPBACK)


Who = Annotated[Caller, Depends(identify)]
