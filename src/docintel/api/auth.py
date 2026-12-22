"""Who may call the API, and what they may do.

Three ways in, all optional and combinable:

- **Named API keys** for systems (an ERP, a scanner). The server stores only their SHA-256:
  DOCINTEL_API_KEYS='[{"name": "erp", "role": "uploader", "sha256": "..."}]'   (create one: `docintel key`)
- **Single sign-on** for people: a JWT from the company's identity provider (Entra ID, Keycloak, Okta…), checked
  against the provider's public keys. A group or role in the token decides what the person may do.
- **DOCINTEL_API_KEY**: one key with every permission. Fine for a pilot, not for a bank: it cannot tell people apart.

With none of them, only this machine is served, as "local".
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass

import jwt
from fastapi import HTTPException, Request

from docintel.config import Settings

log = logging.getLogger("docintel.auth")

PERMISSIONS: dict[str, frozenset[str]] = {
    "uploader": frozenset({"submit", "read"}),
    "reviewer": frozenset({"submit", "read", "review"}),
    "auditor": frozenset({"read", "audit"}),
    "admin": frozenset({"submit", "read", "review", "audit", "erase"}),
}
ALGORITHMS = ["RS256", "PS256", "ES256"]  # asymmetric only: a shared-secret token could be forged with the public key


REQUIRED_CLAIMS = ["exp", "iss", "aud", "sub"]


@dataclass(frozen=True)
class Principal:
    name: str
    role: str

    def can(self, permission: str) -> bool:
        return permission in PERMISSIONS[self.role]


def new_key() -> tuple[str, str]:
    """(the key to give to the caller, the hash to configure on the server)."""
    key = f"dik_{secrets.token_urlsafe(32)}"
    return key, hashlib.sha256(key.encode()).hexdigest()


class Authenticator:
    def __init__(self, settings: Settings, jwks: jwt.PyJWKClient | None = None):
        self.s = settings
        for role in [k.role for k in settings.api_keys] + list(settings.oidc_role_map.values()):
            if role not in PERMISSIONS:
                raise ValueError(f"unknown role {role!r}: use one of {', '.join(PERMISSIONS)}")
        if settings.oidc_issuer and not settings.oidc_audience:
            raise ValueError("DOCINTEL_OIDC_AUDIENCE is required: without it, tokens issued for other apps would work")
        self.jwks = jwks or (jwt.PyJWKClient(settings.oidc_jwks_url, timeout=5) if settings.oidc_jwks_url else None)
        if settings.oidc_issuer and self.jwks is None:
            raise ValueError("DOCINTEL_OIDC_JWKS_URL is required with DOCINTEL_OIDC_ISSUER")

    def _by_key(self, key: str) -> Principal | None:
        digest = hashlib.sha256(key.encode()).hexdigest()
        found = None
        for k in self.s.api_keys:  # no early exit: the time taken says nothing about which key matched
            if hmac.compare_digest(k.sha256.lower(), digest):
                found = Principal(k.name, k.role)
        if self.s.api_key and hmac.compare_digest(self.s.api_key.get_secret_value().encode(), key.encode()):
            found = found or Principal("api-key", "admin")
        return found

    def _by_token(self, token: str) -> Principal:
        assert self.jwks is not None
        try:
            signing_key = self.jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, signing_key, algorithms=ALGORITHMS, audience=self.s.oidc_audience,
                                issuer=self.s.oidc_issuer, options={"require": REQUIRED_CLAIMS})  # fmt: skip
        except jwt.PyJWKClientConnectionError as exc:
            log.error("identity provider unreachable", extra={"error": str(exc)[:200]})
            raise HTTPException(status_code=503, detail="the identity provider is not reachable") from None
        except (jwt.PyJWTError, ValueError) as exc:
            log.warning("token refused", extra={"reason": type(exc).__name__})
            raise HTTPException(status_code=401, detail="invalid or expired token") from None
        groups = claims.get(self.s.oidc_role_claim) or []
        groups = [groups] if isinstance(groups, str) else groups
        roles = [self.s.oidc_role_map[g] for g in groups if g in self.s.oidc_role_map]
        if not roles:
            raise HTTPException(status_code=403, detail="your account has no role in this application")
        name = claims.get("preferred_username") or claims.get("email") or claims["sub"]
        return Principal(str(name)[:200], max(roles, key=lambda r: len(PERMISSIONS[r])))

    def identify(self, request: Request) -> Principal:
        if key := request.headers.get("x-api-key"):
            if principal := self._by_key(key):
                return principal
            raise HTTPException(status_code=401, detail="invalid X-API-Key")
        header = request.headers.get("authorization", "")
        if self.jwks and header[:7].lower() == "bearer ":
            return self._by_token(header[7:].strip())
        if self.s.auth_enabled:
            raise HTTPException(status_code=401, detail="sign in: send X-API-Key or Authorization: Bearer",
                                headers={"WWW-Authenticate": "Bearer"})  # fmt: skip
        if not is_loopback(request.client.host if request.client else ""):
            raise HTTPException(status_code=403, detail="no authentication is configured: only local calls are served")
        return Principal("local", "admin")

    def require(self, permission: str) -> Callable[[Request], Principal]:
        def dependency(request: Request) -> Principal:
            principal = self.identify(request)
            if not principal.can(permission):
                raise HTTPException(status_code=403, detail=f"the role '{principal.role}' cannot {permission}")
            return principal

        return dependency


def is_loopback(host: str) -> bool:
    if host in ("localhost", "testclient"):  # Starlette's in-process test client
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
