"""The Backstage "Onboard Courier Tenant" skeleton must render to a tenant pack the platform accepts."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[3]
SKELETON = ROOT / "backstage" / "templates" / "onboard-courier-tenant" / "skeleton" / "tenant.json"
VALUES = {"tenantId": "caribe-express", "name": "Caribe Express (demo)", "city": "La Romana", "casilleroPrefix": "CE",
          "ncfPrefix": "B02", "ratePerLb": 2.4, "minLb": 1, "volumetricDivisor": 166, "fuelPct": 0.07,
          "handlingFeeUsd": 1.25, "insurancePct": 0.01, "insuranceMinValueUsd": 100, "fxDopPerUsd": 60.5,
          "crmAdapter": "local_mock", "crmBaseUrl": ""}


def render(text: str, values: dict) -> str:  # Backstage nunjucks subset used by the skeleton
    return re.sub(r"\$\{\{\s*values\.(\w+)\s*\}\}", lambda m: str(values[m.group(1)]), text)


@pytest.fixture
def onboarded(tmp_path, monkeypatch):
    from cargamesh_common.rules import load_rate_cards, load_tenants
    from cargamesh_common.settings import get_settings

    data = tmp_path / "data"
    (data / "tenants" / VALUES["tenantId"]).mkdir(parents=True)
    (data / "seed").symlink_to(ROOT / "data" / "seed")
    (data / "tenants" / VALUES["tenantId"] / "tenant.json").write_text(render(SKELETON.read_text(), VALUES))
    monkeypatch.setenv("DATA_DIR", str(data))
    for fn in (get_settings, load_tenants, load_rate_cards):
        fn.cache_clear()
    yield data
    monkeypatch.delenv("DATA_DIR")
    for fn in (get_settings, load_tenants, load_rate_cards):
        fn.cache_clear()


def test_skeleton_renders_valid_json():
    pack = json.loads(render(SKELETON.read_text(), VALUES))
    assert pack["tenant"]["casillero_prefix"] == "CE" and pack["rate_card"]["rate_per_lb"] == 2.4


async def test_onboarded_tenant_is_served(onboarded, tmp_path):
    from cargamesh_common.rules import load_rate_cards, load_tenants
    from crm_api.main import create_app

    assert "caribe-express" in {t.id for t in load_tenants()}
    assert load_rate_cards()["caribe-express"].volumetric_divisor == 166
    app = create_app(f"sqlite:///{tmp_path / 'crm.db'}")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://crm",
                                     headers={"Authorization": "Bearer local-dev-crm-key", "X-Tenant-ID": "caribe-express"}) as c:
            assert (await c.get("/v1/tenants/caribe-express")).json()["casillero_prefix"] == "CE"
            assert (await c.get("/v1/rate-card")).json()["rate_per_lb"] == 2.4


def test_duplicate_casillero_prefix_is_rejected(onboarded):
    from cargamesh_common.rules import load_tenants

    path = onboarded / "tenants" / "caribe-express" / "tenant.json"
    path.write_text(render(SKELETON.read_text(), {**VALUES, "casilleroPrefix": "RA"}))
    load_tenants.cache_clear()
    with pytest.raises(ValueError, match="unique"):
        load_tenants()
