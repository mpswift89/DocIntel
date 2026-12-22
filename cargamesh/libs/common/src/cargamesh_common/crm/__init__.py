from __future__ import annotations

import httpx

from ..secrets import get_secret_provider
from ..settings import Settings, get_settings
from .base import BaseCRMAdapter, CRMError
from .generic_rest import GenericRestCRMAdapter
from .local_mock import LocalMockCRMAdapter

__all__ = ["BaseCRMAdapter", "CRMError", "GenericRestCRMAdapter", "LocalMockCRMAdapter", "build_crm_adapter"]


def build_crm_adapter(
    settings: Settings | None = None, *, transport: httpx.AsyncBaseTransport | None = None
) -> BaseCRMAdapter:
    """Select the CRM boundary from CRM_ADAPTER. `transport` lets tests/evals run in-process."""
    settings = settings or get_settings()
    api_key = get_secret_provider().get_or(settings.crm_api_key_secret, "")
    if settings.crm_adapter == "generic_rest_crm":
        mapping = settings.crm_mapping_file or str(settings.seed_dir / "crm_mappings" / "cargamesh_crm_api.yaml")
        return GenericRestCRMAdapter(mapping, api_key, base_url=settings.crm_api_url, transport=transport)
    return LocalMockCRMAdapter(settings.crm_api_url, api_key, transport=transport)
