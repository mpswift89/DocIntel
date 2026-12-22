"""Authentication, tenant scoping and permissions shared by every router.

Two kinds of callers:
- **service**: the CargaMesh agents and MCP servers, with `Authorization: Bearer <CRM_API_KEY>`. They get every
  permission and act on the tenant named in `X-Tenant-ID`.
- **user**: staff signed in through `POST /v1/auth/login` (the macOS app). They get an opaque session token. Their
  tenant is fixed by their account, so an `X-Tenant-ID` naming a different tenant is refused. Their role decides
  what they can do (ROLE_PERMISSIONS).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Annotated

from cargamesh_common.settings import get_settings
from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from .db import TenantRow, now
from .models import SessionRow, UserRow

# ------------------------------------------------------------------------------------------- permissions
PERMISSIONS = (
    "customers.read", "customers.write",
    "packages.read", "packages.write", "packages.status",
    "manifests.write",
    "invoices.read", "invoices.issue", "invoices.void",
    "payments.write", "expenses.write", "reports.read",
    "settings.write", "users.manage",
    "ai.use", "ai.approve",
)
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "admin": frozenset(PERMISSIONS),
    "manager": frozenset(p for p in PERMISSIONS if p != "users.manage"),
    "accounting": frozenset({"customers.read", "packages.read", "invoices.read", "invoices.issue", "invoices.void",
                             "payments.write", "expenses.write", "reports.read", "ai.use"}),
    "warehouse_mia": frozenset({"customers.read", "packages.read", "packages.write", "packages.status",
                                "manifests.write", "ai.use", "ai.approve"}),
    "operations_dr": frozenset({"customers.read", "packages.read", "packages.status", "manifests.write", "ai.use"}),
    "cashier": frozenset({"customers.read", "customers.write", "packages.read", "packages.status",
                          "invoices.read", "invoices.issue", "payments.write"}),
    "customer_service": frozenset({"customers.read", "customers.write", "packages.read", "packages.write",
                                   "invoices.read", "ai.use"}),
    "driver": frozenset({"packages.read", "packages.status"}),
}
ROLES = tuple(ROLE_PERMISSIONS)

MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)
MIN_PASSWORD_LEN = 10


# ------------------------------------------------------------------------------------------- passwords
_N, _R, _P = 2**15, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r), p=int(p),
                                maxmem=64 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(digest, base64.b64decode(hash_b64))
    except (ValueError, TypeError):
        return False


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LEN:
        raise HTTPException(422, f"password must be at least {MIN_PASSWORD_LEN} characters")
    if password.isdigit() or password.isalpha():
        raise HTTPException(422, "password must mix letters with digits or symbols")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(db: Session, user: UserRow, client: str = "") -> str:
    token = "cms_" + secrets.token_urlsafe(32)
    t = now()
    db.add(SessionRow(token_hash=token_hash(token), user_id=user.id, tenant_id=user.tenant_id, created_at=t,
                      last_seen_at=t, expires_at=t + timedelta(hours=get_settings().crm_session_hours), client=client[:200]))
    return token


# ------------------------------------------------------------------------------------------- principal
@dataclass(frozen=True)
class Principal:
    kind: str  # service | user
    name: str
    tenant_id: str | None = None  # fixed for users, None for the service principal
    user_id: str | None = None
    role: str = "service"
    permissions: frozenset[str] = field(default_factory=lambda: frozenset(PERMISSIONS))

    def can(self, permission: str) -> bool:
        return permission in self.permissions

    @property
    def actor(self) -> str:  # what the audit log and tracking events record
        return f"user:{self.name}" if self.kind == "user" else "agent"


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.sessionmaker() as db:
        yield db


def principal(request: Request, db: Annotated[Session, Depends(get_db)],
              authorization: Annotated[str | None, Header()] = None) -> Principal:
    api_key: str = request.app.state.api_key
    token = authorization[7:].strip() if authorization and authorization[:7].lower() == "bearer " else ""
    if token.startswith("cms_"):
        sess = db.get(SessionRow, token_hash(token))
        t = now()
        if sess is None or sess.revoked_at is not None or sess.expires_at <= t:
            raise HTTPException(401, "session expired or invalid; sign in again")
        user = db.get(UserRow, sess.user_id)
        if user is None or not user.active:
            raise HTTPException(401, "user disabled")
        if (t - sess.last_seen_at).total_seconds() > 60:  # cheap sliding activity marker
            sess.last_seen_at = t
            db.commit()
        return Principal("user", user.email, user.tenant_id, user.id, user.role,
                         ROLE_PERMISSIONS.get(user.role, frozenset()))
    if api_key and not (token and hmac.compare_digest(token, api_key)):
        raise HTTPException(401, "invalid credentials")
    return Principal("service", "cargamesh-agent")


def tenant(request: Request, db: Annotated[Session, Depends(get_db)],
           p: Annotated[Principal, Depends(principal)],
           x_tenant_id: Annotated[str | None, Header()] = None) -> TenantRow:
    tenant_id = x_tenant_id or p.tenant_id
    if not tenant_id:
        raise HTTPException(400, "X-Tenant-ID header required")
    if p.tenant_id and tenant_id != p.tenant_id:
        raise HTTPException(403, "your account belongs to another tenant")
    row = db.get(TenantRow, tenant_id)
    if row is None or not row.active:
        raise HTTPException(404, f"unknown tenant {tenant_id}")
    request.state.principal = p
    return row


def require(permission: str):
    def check(p: Annotated[Principal, Depends(principal)]) -> Principal:
        if not p.can(permission):
            raise HTTPException(403, f"your role ({p.role}) lacks '{permission}'")
        return p

    return check


Db = Annotated[Session, Depends(get_db)]
Tenant = Annotated[TenantRow, Depends(tenant)]
Who = Annotated[Principal, Depends(principal)]
