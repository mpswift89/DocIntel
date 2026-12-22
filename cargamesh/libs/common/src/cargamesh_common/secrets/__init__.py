"""BaseSecretProvider: env vars locally, Google Secret Manager on GCP."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from functools import lru_cache

from ..settings import Settings, get_settings

# Local development defaults so `make dev` works with zero configuration.
# They are NOT secret; production values come from Secret Manager.
_LOCAL_DEFAULTS = {
    "HITL_SIGNING_KEY": "local-dev-hitl-signing-key-change-me",
    "SERVICE_TOKEN": "local-dev-service-token",
    "CRM_API_KEY": "local-dev-crm-key",
}


class SecretNotFound(KeyError):
    pass


class BaseSecretProvider(ABC):
    @abstractmethod
    def get(self, name: str) -> str: ...

    def get_or(self, name: str, default: str) -> str:
        try:
            return self.get(name)
        except SecretNotFound:
            return default


class EnvSecretProvider(BaseSecretProvider):
    def __init__(self, allow_local_defaults: bool = True):
        self.allow_local_defaults = allow_local_defaults

    def get(self, name: str) -> str:
        value = os.environ.get(name)
        if value:
            return value
        if self.allow_local_defaults and name in _LOCAL_DEFAULTS:
            return _LOCAL_DEFAULTS[name]
        raise SecretNotFound(name)


class GcpSecretManagerProvider(BaseSecretProvider):
    """Reads `projects/<project>/secrets/<name>/versions/latest`, cached per process."""

    def __init__(self, project: str):
        from google.cloud import secretmanager  # lazy: only needed on GCP

        self._client = secretmanager.SecretManagerServiceClient()
        self._project = project
        self._cache: dict[str, str] = {}

    def get(self, name: str) -> str:
        if name in self._cache:
            return self._cache[name]
        if os.environ.get(name):  # Cloud Run --set-secrets mounts secrets as env vars
            self._cache[name] = os.environ[name]
            return self._cache[name]
        from google.api_core.exceptions import NotFound

        path = f"projects/{self._project}/secrets/{name.lower().replace('_', '-')}/versions/latest"
        try:
            resp = self._client.access_secret_version(request={"name": path})
        except NotFound as exc:
            raise SecretNotFound(name) from exc
        self._cache[name] = resp.payload.data.decode("utf-8")
        return self._cache[name]


def build_secret_provider(settings: Settings | None = None) -> BaseSecretProvider:
    settings = settings or get_settings()
    if settings.secret_backend == "gcp":
        return GcpSecretManagerProvider(settings.gcp_project)
    return EnvSecretProvider(allow_local_defaults=settings.app_env == "local")


@lru_cache
def get_secret_provider() -> BaseSecretProvider:
    return build_secret_provider()
