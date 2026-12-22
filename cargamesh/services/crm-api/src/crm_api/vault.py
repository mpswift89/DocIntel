"""Encryption at rest for secrets the CRM must store (the DGII signing certificate and its password).

Key: the secret `CRM_DATA_KEY` (a Fernet key) from the secret provider: env var locally, Secret Manager on GCP.
Locally, when unset, a key is generated once into data/runtime/crm-data.key so development works; in any other
environment a missing key is an error. Rotating the key = decrypt with the old one, re-encrypt (crm-admin rotate-key).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from functools import lru_cache

from cargamesh_common.secrets import get_secret_provider
from cargamesh_common.settings import get_settings
from cryptography.fernet import Fernet, InvalidToken


class VaultError(Exception):
    pass


@lru_cache
def _data_key() -> str:
    settings = get_settings()
    key = get_secret_provider().get_or("CRM_DATA_KEY", "")
    if not key:
        if settings.app_env != "local":
            raise VaultError("CRM_DATA_KEY is not configured")
        path = settings.runtime_dir / "crm-data.key"
        if not path.exists():
            path.write_bytes(Fernet.generate_key())
            path.chmod(0o600)
        key = path.read_text().strip()
    return key


@lru_cache
def _fernet() -> Fernet:
    return fernet_for(_data_key())


def fernet_for(key: str | bytes) -> Fernet:
    """A Fernet key as-is; any other secret (e.g. Terraform's 48-char random_password) is stretched with SHA-256.

    Both forms are deterministic, so the same secret always decrypts what it encrypted. Never rotate CRM_DATA_KEY
    without re-encrypting company_profiles.cert_* (docs/crm/RUNBOOK.md → "Rotating CRM_DATA_KEY").
    """
    raw = key.encode() if isinstance(key, str) else key
    try:
        return Fernet(raw)
    except ValueError:
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw).digest()))


def derived_key(purpose: str) -> bytes:
    """A separate secret per purpose, derived from CRM_DATA_KEY."""
    return hmac.new(_data_key().encode(), purpose.encode(), hashlib.sha256).digest()


def encrypt(data: bytes) -> str:
    return _fernet().encrypt(data).decode()


def decrypt(token: str, ttl: int | None = None) -> bytes:
    """`ttl` (seconds) also refuses tokens older than that, e.g. bearer tokens."""
    try:
        return _fernet().decrypt(token.encode(), ttl=ttl)
    except InvalidToken:
        raise VaultError("cannot decrypt: wrong CRM_DATA_KEY or corrupted data") from None
