"""Sign-in, users, branches and company settings (fiscal profile, DGII certificate, e-NCF ranges, FX rates)."""

import base64
import binascii
import uuid
from typing import Annotated

from cargamesh_common.settings import get_settings
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from .. import fiscal
from .. import schemas as S
from ..db import TenantRow, now, record_audit
from ..deps import (
    LOCKOUT,
    MAX_FAILED_LOGINS,
    ROLES,
    Db,
    Principal,
    Tenant,
    Who,
    check_password_policy,
    hash_password,
    new_session,
    require,
    token_hash,
    verify_password,
)
from ..dgii.signing import SigningError
from ..models import BranchRow, FxRateRow, NcfRangeRow, SessionRow, UserRow

router = APIRouter()
Settings = Annotated[Principal, Depends(require("settings.write"))]
Admin = Annotated[Principal, Depends(require("users.manage"))]


# ------------------------------------------------------------------------------------------------ auth
@router.post("/v1/auth/login", tags=["auth"])
def login(body: S.LoginIn, db: Db) -> dict:
    stmt = select(UserRow).where(UserRow.email == body.email.strip().lower())
    if body.tenant_id:
        stmt = stmt.where(UserRow.tenant_id == body.tenant_id)
    users = list(db.scalars(stmt))
    if len(users) > 1:
        raise HTTPException(409, "this email exists in several companies: choose the company")
    user = users[0] if users else None
    t = now()
    if user is not None and user.locked_until and user.locked_until > t:
        raise HTTPException(423, "account temporarily locked after failed sign-ins; try again later")
    if user is None or not user.active or not verify_password(body.password, user.password_hash):
        if user is not None:
            user.failed_logins += 1
            if user.failed_logins >= MAX_FAILED_LOGINS:
                user.locked_until, user.failed_logins = t + LOCKOUT, 0
                record_audit(db, user.tenant_id, f"user:{user.email}", "auth.locked", "user", user.id)
            db.commit()
        raise HTTPException(401, "wrong email or password")
    user.failed_logins, user.locked_until, user.last_login_at = 0, None, t
    token = new_session(db, user, body.client)
    record_audit(db, user.tenant_id, f"user:{user.email}", "auth.login", "user", user.id, {"client": body.client})
    db.commit()
    tenant = db.get(TenantRow, user.tenant_id)
    return {"token": token, "expires_in": get_settings().crm_session_hours * 3600, "user": S.user(user),
            "tenant": {"id": tenant.id, "name": tenant.name, "casillero_prefix": tenant.casillero_prefix}}


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def local_autologin_allowed(request: Request) -> bool:
    """Passwordless sign-in exists only for a local development server, and only for callers on the same machine."""
    settings = get_settings()
    host = request.client.host if request.client else ""
    return settings.app_env == "local" and settings.crm_local_autologin and host in LOOPBACK


class LocalSessionIn(BaseModel):
    tenant_id: str | None = None


@router.get("/v1/auth/local-session", tags=["auth"])
def local_session_info(request: Request, db: Db) -> dict:
    """Whether this server offers passwordless local sign-in, and for which demo couriers."""
    if not local_autologin_allowed(request):
        return {"available": False, "tenants": []}
    rows = db.execute(select(TenantRow.id, TenantRow.name).join(UserRow, UserRow.tenant_id == TenantRow.id)
                      .where(UserRow.role == "admin", UserRow.active.is_(True)).distinct())
    rank = _tenant_rank()
    tenants = sorted(rows, key=lambda r: (rank.get(r[0], len(rank)), r[0]))
    return {"available": True, "tenants": [{"id": i, "name": n} for i, n in tenants]}


def _tenant_rank() -> dict[str, int]:
    """Configured order of the couriers (data/seed/tenants.json first): the first one is the local default."""
    from cargamesh_common.rules import load_tenants

    return {t.id: i for i, t in enumerate(load_tenants())}


@router.post("/v1/auth/local-session", tags=["auth"])
def local_session(body: LocalSessionIn, request: Request, db: Db) -> dict:
    """Sign in as the courier's admin without a password: APP_ENV=local + loopback caller only (404 otherwise)."""
    if not local_autologin_allowed(request):
        raise HTTPException(404, "Not Found")
    stmt = select(UserRow).where(UserRow.role == "admin", UserRow.active.is_(True))
    if body.tenant_id:
        stmt = stmt.where(UserRow.tenant_id == body.tenant_id)
    rank = _tenant_rank()
    admins = sorted(db.scalars(stmt), key=lambda u: (rank.get(u.tenant_id, len(rank)), u.tenant_id, u.created_at))
    user = admins[0] if admins else None
    if user is None:
        raise HTTPException(409, "no local admin user: start the server with APP_ENV=local so demo data is seeded")
    user.last_login_at = now()
    token = new_session(db, user, "local-autologin")
    record_audit(db, user.tenant_id, f"user:{user.email}", "auth.local_login", "user", user.id)
    db.commit()
    tenant = db.get(TenantRow, user.tenant_id)
    return {"token": token, "expires_in": get_settings().crm_session_hours * 3600, "user": S.user(user),
            "tenant": {"id": tenant.id, "name": tenant.name, "casillero_prefix": tenant.casillero_prefix}}


@router.post("/v1/auth/logout", tags=["auth"])
def logout(db: Db, who: Who, authorization: Annotated[str | None, Header()] = None) -> dict:
    token = (authorization or "")[7:].strip()
    sess = db.get(SessionRow, token_hash(token)) if who.kind == "user" else None
    if sess and sess.revoked_at is None:
        sess.revoked_at = now()
        db.commit()
    return {"ok": True}


@router.get("/v1/auth/me", tags=["auth"])
def me(db: Db, who: Who, t: Tenant) -> dict:
    out = {"kind": who.kind, "role": who.role, "permissions": sorted(who.permissions),
           "tenant": {"id": t.id, "name": t.name, "casillero_prefix": t.casillero_prefix}}
    if who.user_id:
        out["user"] = S.user(db.get(UserRow, who.user_id))
    return out


@router.post("/v1/auth/password", tags=["auth"])
def change_password(body: S.PasswordIn, db: Db, who: Who) -> dict:
    user = db.get(UserRow, who.user_id) if who.user_id else None
    if user is None or not verify_password(body.current_password, user.password_hash):
        raise HTTPException(403, "current password is wrong")
    check_password_policy(body.new_password)
    user.password_hash = hash_password(body.new_password)
    for s in db.scalars(select(SessionRow).where(SessionRow.user_id == user.id, SessionRow.revoked_at.is_(None))):
        s.revoked_at = now()  # signs out every device; the app signs in again with the new password
    record_audit(db, user.tenant_id, who.actor, "auth.password_changed", "user", user.id)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------------------------------------ users
@router.get("/v1/crm/users", tags=["admin"])
def list_users(db: Db, t: Tenant, _: Admin) -> dict:
    rows = db.scalars(select(UserRow).where(UserRow.tenant_id == t.id).order_by(UserRow.full_name))
    return {"items": [S.user(u) for u in rows], "roles": list(ROLES)}


@router.post("/v1/crm/users", status_code=201, tags=["admin"])
def create_user(body: S.UserIn, db: Db, t: Tenant, who: Admin) -> dict:
    if body.role not in ROLES:
        raise HTTPException(422, f"role must be one of {', '.join(ROLES)}")
    if not body.password:
        raise HTTPException(422, "an initial password is required")
    check_password_policy(body.password)
    email = body.email.strip().lower()
    if db.scalars(select(UserRow).where(UserRow.tenant_id == t.id, UserRow.email == email)).first():
        raise HTTPException(409, "a user with this email already exists")
    u = UserRow(id=f"usr_{uuid.uuid4().hex[:12]}", tenant_id=t.id, email=email, full_name=body.full_name,
                role=body.role, password_hash=hash_password(body.password), branch_id=body.branch_id,
                active=body.active)
    db.add(u)
    record_audit(db, t.id, who.actor, "user.created", "user", u.id, {"email": email, "role": body.role})
    db.commit()
    return S.user(u)


@router.put("/v1/crm/users/{user_id}", tags=["admin"])
def update_user(user_id: str, body: S.UserIn, db: Db, t: Tenant, who: Admin) -> dict:
    u = db.get(UserRow, user_id)
    if u is None or u.tenant_id != t.id:
        raise HTTPException(404, "user not found")
    if body.role not in ROLES:
        raise HTTPException(422, "unknown role")
    if u.id == who.user_id and (body.role != "admin" or not body.active):
        raise HTTPException(409, "you cannot remove your own admin access")
    u.full_name, u.role, u.branch_id, u.active = body.full_name, body.role, body.branch_id, body.active
    if body.password:
        check_password_policy(body.password)
        u.password_hash = hash_password(body.password)
    if not body.active or body.password:
        for s in db.scalars(select(SessionRow).where(SessionRow.user_id == u.id, SessionRow.revoked_at.is_(None))):
            s.revoked_at = now()
    record_audit(db, t.id, who.actor, "user.updated", "user", u.id,
                 {"role": u.role, "active": u.active, "password_reset": bool(body.password)})
    db.commit()
    return S.user(u)


# ------------------------------------------------------------------------------------------------ branches
@router.get("/v1/crm/branches", tags=["admin"])
def list_branches(db: Db, t: Tenant) -> dict:
    rows = db.scalars(select(BranchRow).where(BranchRow.tenant_id == t.id).order_by(BranchRow.kind.desc(),
                                                                                     BranchRow.name))
    return {"items": [S.branch(b) for b in rows]}


@router.post("/v1/crm/branches", status_code=201, tags=["admin"])
def create_branch(body: S.BranchIn, db: Db, t: Tenant, who: Settings) -> dict:
    if db.scalars(select(BranchRow).where(BranchRow.tenant_id == t.id, BranchRow.code == body.code)).first():
        raise HTTPException(409, "branch code already used")
    b = BranchRow(id=f"br_{uuid.uuid4().hex[:10]}", tenant_id=t.id, **body.model_dump())
    db.add(b)
    record_audit(db, t.id, who.actor, "branch.created", "branch", b.id, {"code": b.code})
    db.commit()
    return S.branch(b)


@router.put("/v1/crm/branches/{branch_id}", tags=["admin"])
def update_branch(branch_id: str, body: S.BranchIn, db: Db, t: Tenant, who: Settings) -> dict:
    b = db.get(BranchRow, branch_id)
    if b is None or b.tenant_id != t.id:
        raise HTTPException(404, "branch not found")
    for k, v in body.model_dump().items():
        setattr(b, k, v)
    record_audit(db, t.id, who.actor, "branch.updated", "branch", b.id)
    db.commit()
    return S.branch(b)


# ------------------------------------------------------------------------------------------------ company
@router.get("/v1/crm/settings/company", tags=["settings"])
def get_company(db: Db, t: Tenant) -> dict:
    c = fiscal.company(db, t)
    db.commit()
    return S.company(c)


@router.put("/v1/crm/settings/company", tags=["settings"])
def put_company(body: S.CompanyIn, db: Db, t: Tenant, who: Settings) -> dict:
    from ..dgii.ecf_xml import valid_rnc

    if body.rnc and not valid_rnc(body.rnc):
        raise HTTPException(422, "RNC must be 9 digits (or 11 for a cédula)")
    c = fiscal.company(db, t)
    if body.dgii_environment != "simulator" and "NOT VALID FOR DGII" in c.cert_subject:
        raise HTTPException(409, "install the company's real certificate before switching to a DGII environment")
    before = S.company(c)
    for k, v in body.model_dump().items():
        setattr(c, k, v)
    record_audit(db, t.id, who.actor, "company.updated", "company", t.id,
                 {"from_env": before["dgii_environment"], "to_env": c.dgii_environment})
    db.commit()
    return S.company(c)


@router.post("/v1/crm/settings/certificate", tags=["settings"])
def upload_certificate(body: S.CertificateIn, db: Db, t: Tenant, who: Settings) -> dict:
    try:
        p12 = base64.b64decode(body.p12_base64, validate=True)
    except binascii.Error:
        raise HTTPException(422, "p12_base64 is not valid base64") from None
    c = fiscal.company(db, t)
    try:
        signer = fiscal.store_certificate(c, p12, body.password)
    except SigningError as exc:
        raise HTTPException(422, str(exc)) from None
    record_audit(db, t.id, who.actor, "certificate.installed", "company", t.id,
                 {"subject": signer.subject, "expires": signer.not_after.isoformat()})
    db.commit()
    return S.company(c)


# ------------------------------------------------------------------------------------------------ e-NCF ranges
@router.get("/v1/crm/settings/ncf-ranges", tags=["settings"])
def list_ranges(db: Db, t: Tenant) -> dict:
    rows = db.scalars(select(NcfRangeRow).where(NcfRangeRow.tenant_id == t.id)
                      .order_by(NcfRangeRow.ecf_type, NcfRangeRow.seq_from))
    return {"items": [S.ncf_range(r) for r in rows]}


@router.post("/v1/crm/settings/ncf-ranges", status_code=201, tags=["settings"])
def add_range(body: S.NcfRangeIn, db: Db, t: Tenant, who: Settings) -> dict:
    if body.seq_to < body.seq_from:
        raise HTTPException(422, "seq_to must be ≥ seq_from")
    overlap = db.scalars(select(NcfRangeRow).where(
        NcfRangeRow.tenant_id == t.id, NcfRangeRow.ecf_type == body.ecf_type,
        NcfRangeRow.seq_from <= body.seq_to, NcfRangeRow.seq_to >= body.seq_from)).first()
    if overlap:
        raise HTTPException(409, f"overlaps range {overlap.seq_from}–{overlap.seq_to}")
    r = NcfRangeRow(id=f"rng_{uuid.uuid4().hex[:10]}", tenant_id=t.id, ecf_type=body.ecf_type,
                    seq_from=body.seq_from, seq_to=body.seq_to, next_seq=body.seq_from, expires_on=body.expires_on,
                    authorization_ref=body.authorization_ref)
    db.add(r)
    record_audit(db, t.id, who.actor, "ncf_range.added", "ncf_range", r.id, body.model_dump(mode="json"))
    db.commit()
    return S.ncf_range(r)


@router.post("/v1/crm/settings/ncf-ranges/{range_id}/deactivate", tags=["settings"])
def deactivate_range(range_id: str, db: Db, t: Tenant, who: Settings) -> dict:
    r = db.get(NcfRangeRow, range_id)
    if r is None or r.tenant_id != t.id:
        raise HTTPException(404, "range not found")
    r.active = False
    record_audit(db, t.id, who.actor, "ncf_range.deactivated", "ncf_range", r.id)
    db.commit()
    return S.ncf_range(r)


# ------------------------------------------------------------------------------------------------ FX
@router.get("/v1/crm/settings/fx-rates", tags=["settings"])
def list_fx(db: Db, t: Tenant) -> dict:
    rows = db.scalars(select(FxRateRow).where(FxRateRow.tenant_id == t.id).order_by(FxRateRow.day.desc()).limit(90))
    return {"items": [{"day": r.day.isoformat(), "usd_dop": S.m(r.usd_dop), "source": r.source} for r in rows]}


@router.put("/v1/crm/settings/fx-rates", tags=["settings"])
def set_fx(body: S.FxRateIn, db: Db, t: Tenant, who: Annotated[Principal, Depends(require("invoices.issue"))]
           ) -> dict:
    row = db.get(FxRateRow, (t.id, body.day))
    if row is None:
        row = FxRateRow(tenant_id=t.id, day=body.day, usd_dop=body.usd_dop, source=body.source)
        db.add(row)
    else:
        row.usd_dop, row.source = body.usd_dop, body.source
    record_audit(db, t.id, who.actor, "fx.set", "fx_rate", body.day.isoformat(), {"usd_dop": str(body.usd_dop)})
    db.commit()
    return {"day": body.day.isoformat(), "usd_dop": S.m(row.usd_dop), "source": row.source}
