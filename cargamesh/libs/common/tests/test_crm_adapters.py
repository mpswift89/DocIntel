"""Both CRM adapters must behave identically against the same CRM (BaseCRMAdapter contract test).

`generic_rest_crm` is driven purely by the YAML mapping in data/seed/crm_mappings; if it can run the whole
package lifecycle against crm-api, the same mapping mechanism is what a vendor CRM integration plugs into.
"""

from __future__ import annotations

import httpx
import pytest
from cargamesh_common.crm import CRMError, GenericRestCRMAdapter, LocalMockCRMAdapter
from cargamesh_common.settings import get_settings

KEY = "local-dev-crm-key"
T = "ruta-azul"


@pytest.fixture(params=["local_mock", "generic_rest_crm"])
async def adapter(request, crm_app):
    transport = httpx.ASGITransport(app=crm_app)
    if request.param == "local_mock":
        a = LocalMockCRMAdapter("http://crm", KEY, transport=transport)
    else:
        mapping = get_settings().seed_dir / "crm_mappings" / "cargamesh_crm_api.yaml"
        a = GenericRestCRMAdapter(mapping, KEY, base_url="http://crm", transport=transport)
    yield a
    await a.aclose()


async def test_reads(adapter):
    tenant = await adapter.get_tenant(T)
    assert tenant and tenant.casillero_prefix == "RA"
    client = await adapter.get_client_by_casillero(T, "RA-10001")
    assert client and client.id == "cl_ruta-azul_10001"
    assert (await adapter.get_client(T, client.id)).casillero == "RA-10001"
    assert await adapter.get_client_by_casillero(T, "RA-99999") is None
    assert any(c.id == client.id for c in await adapter.search_clients(T, client.name.split()[0]))
    card = await adapter.get_rate_card(T)
    assert card and card.rate_per_lb == 2.25
    assert (await adapter.get_stats(T))["clients"] > 0


async def test_tenant_isolation(adapter):
    assert await adapter.get_client_by_casillero("ambar-box", "RA-10001") is None


async def test_full_package_lifecycle_is_idempotent(adapter):
    client = await adapter.get_client_by_casillero(T, "RA-10002")
    data = {"tracking": "1Z999AA10000000001", "weight_lb": 3.2, "client_id": client.id, "casillero": client.casillero,
            "carrier": "ups", "merchant": "Gadget Depot (demo)"}
    pkg = await adapter.register_package(T, data, "test:register")
    again = await adapter.register_package(T, data, "test:register")
    assert again.id == pkg.id and pkg.status == "received_mia"
    assert (await adapter.get_package_by_tracking(T, "1Z999AA10000000001")).id == pkg.id

    valuation = {"declared_value_usd": 80.0, "invoice_value_usd": 80.0, "customs_value_usd": 80.0, "billable_lb": 4.0,
                 "categories": ["electronics"], "review_reasons": [], "duties": {"total_duties_usd": 0.0}}
    valued = await adapter.apply_valuation(T, pkg.id, valuation, "test:valuation")
    assert valued.status == "valued" and valued.customs_value_usd == 80.0

    billing = {"total_usd": 12.34, "total_dop": 746.57, "fx_dop_per_usd": 60.5, "freight_usd": 9.0}
    inv = await adapter.create_billing_invoice(T, pkg.id, billing, "test:bill")
    replay = await adapter.create_billing_invoice(T, pkg.id, billing, "test:bill")
    assert inv["number"] == replay["number"] and inv["ncf"] == ""
    final = await adapter.get_package(T, pkg.id)
    assert final.status == "ready_for_dispatch" and final.billing_invoice_id == inv["id"]

    with pytest.raises(CRMError) as e:  # a second invoice under a new key is refused
        await adapter.create_billing_invoice(T, pkg.id, billing, "test:bill-2")
    assert e.value.status == 409
    with pytest.raises(CRMError):  # valuation is locked once billed
        await adapter.apply_valuation(T, pkg.id, valuation, "test:valuation-2")


async def test_hold_and_prealert(adapter):
    client = await adapter.get_client_by_casillero(T, "RA-10003")
    pre = await adapter.create_prealert(T, {"client_id": client.id, "tracking": "TBA000000000777", "merchant": "ToyVerse (demo)",
                                            "declared_value_usd": 25.0, "description": "LEGO", "invoice_text": None}, "test:pre")
    assert (await adapter.find_prealert(T, "TBA000000000777")).id == pre.id
    pkg = await adapter.register_package(T, {"tracking": "TBA000000000777", "weight_lb": 1.0, "client_id": client.id}, "test:r2")
    held = await adapter.set_package_hold(T, pkg.id, "no_invoice", "client asked for invoice", "test:hold")
    assert held.status == "on_hold" and held.hold_reason == "no_invoice"
    note = await adapter.add_note(T, pkg.id, "agent", "WhatsApp sent", "test:note")
    assert note["body"] == "WhatsApp sent"
