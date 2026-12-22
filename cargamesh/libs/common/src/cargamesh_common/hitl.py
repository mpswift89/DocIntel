"""Human-in-the-loop approval tokens.

When a reviewer approves a run, the orchestrator mints one token per guarded write. A token is an
HMAC-SHA256-signed claim set binding (tenant, package, action, sha256(payload), expiry), so it
cannot be replayed against a different package, a different action, or an edited payload.
The mcp-crm-write server verifies it independently before touching the CRM.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from pydantic import BaseModel


class ApprovalClaims(BaseModel):
    approval_id: str
    tenant_id: str
    package_id: str
    action: str
    digest: str
    approver: str
    exp: int


def canonical_json(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


def payload_digest(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def mint_token(
    key: str,
    *,
    approval_id: str,
    tenant_id: str,
    package_id: str,
    action: str,
    payload: Any,
    approver: str,
    ttl_s: int = 1800,
) -> str:
    claims = ApprovalClaims(
        approval_id=approval_id,
        tenant_id=tenant_id,
        package_id=package_id,
        action=action,
        digest=payload_digest(payload),
        approver=approver,
        exp=int(time.time()) + ttl_s,
    )
    body = _b64(canonical_json(claims.model_dump()))
    sig = _b64(hmac.new(key.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(
    key: str, token: str | None, *, tenant_id: str, package_id: str, action: str, payload: Any
) -> tuple[bool, str, ApprovalClaims | None]:
    if not token:
        return False, "approval token required", None
    try:
        body, sig = token.split(".", 1)
    except ValueError:
        return False, "malformed approval token", None
    expected = _b64(hmac.new(key.encode(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig):
        return False, "invalid approval token signature", None
    claims = ApprovalClaims.model_validate_json(_unb64(body))
    if claims.exp < time.time():
        return False, "approval token expired", claims
    if (claims.tenant_id, claims.package_id, claims.action) != (tenant_id, package_id, action):
        return False, "approval token was issued for a different tenant/package/action", claims
    if claims.digest != payload_digest(payload):
        return False, "payload differs from the approved payload", claims
    return True, "ok", claims
