"""Invoice parser (incl. regressions found while fuzzing), carrier detection, HITL tokens and the memory bus."""

from __future__ import annotations

import asyncio

import pytest
from cargamesh_common.bus import MemoryEventBus
from cargamesh_common.carriers import detect_carrier, extract_casillero, normalize_tracking
from cargamesh_common.hitl import mint_token, verify_token
from cargamesh_common.invoices import parse_invoice_text
from cargamesh_common.rules import load_tariff_rules
from cargamesh_common.synth import Synth


# ----------------------------------------------------------------------------- invoices
@pytest.mark.parametrize("style", ["clean", "table", "ocr", "split", "eur"])
def test_parser_recovers_customs_value_on_synthetic_invoices(style):
    s = Synth(7)
    fx = load_tariff_rules().fx_to_usd
    for _ in range(150):
        items = [s.item() for _ in range(s.r.randint(1, 3))]
        if s.r.random() < 0.3:
            items[0]["qty"] = s.r.randint(2, 4)
        disc = round(s.r.uniform(1, 10), 2) if s.r.random() < 0.3 else 0.0
        text, value = s.invoice(items, items[0]["merchant"], style=style, discount=disc,
                                currency="EUR" if style == "eur" else "USD")
        inv = parse_invoice_text(text)
        expected = round(value * fx.get(inv.currency, 1.0), 2)
        assert inv.customs_value_usd == pytest.approx(expected, abs=0.02), text
        assert inv.confidence >= 0.6, (inv.warnings, text)


def test_totals_only_is_low_confidence_and_unreadable_has_no_value():
    s = Synth(3)
    it = s.item()
    text, _ = s.invoice([it], it["merchant"], style="totals_only")
    assert parse_invoice_text(text).confidence < 0.6
    text, _ = s.invoice([it], it["merchant"], style="unreadable")
    assert parse_invoice_text(text).customs_value_usd is None


@pytest.mark.parametrize(("text", "qty", "value"), [
    ("1 x 55 inch 4K Smart TV   $499.00\nSubtotal: $499.00\nTotal: $533.93", 1, 499.00),
    ("Running Shoes Revolution 7    89.99    89.99\nSubtotal 89.99\nTotal 96.29", 1, 89.99),
    ("Stainless Bottle Qty: 2 @ 52,73\nSUBT0TAL 105,46\nT0TAL 112,84", 2, 105.46),
    ("1 x Smartphone 128GB Unlocked   $299.00\nSubtotal: $299.00\nTotal: $319.93", 1, 299.00),
    ("3 x Athletic Socks 6-Pack   $24.00\nSubtotal: $24.00\nTotal: $25.68", 3, 24.00),
])
def test_parser_regressions(text, qty, value):
    inv = parse_invoice_text(text)
    assert inv.customs_value_usd == pytest.approx(value, abs=0.01)
    assert inv.lines and inv.lines[0].qty == qty
    assert inv.confidence >= 0.6


def test_customs_value_excludes_sales_tax_and_shipping():
    inv = parse_invoice_text("2 x Throw Pillow  $40.00\nSubtotal: $40.00\nShipping: $9.99\nTax: $2.80\nOrder Total: $52.79")
    assert inv.customs_value_usd == 40.00 and inv.shipping == 9.99 and inv.tax == 2.80


# ----------------------------------------------------------------------------- carriers / labels
@pytest.mark.parametrize(("tracking", "carrier"), [
    ("1Z999AA10123456784", "ups"), ("TBA123456789012", "amazon"), ("9400111899223197428490", "usps"),
    ("771234567890", "fedex"), ("3000000123", "dhl"), (" 1z999aa1-0123 456784 ", "ups"),
])
def test_detect_carrier(tracking, carrier):
    assert detect_carrier(normalize_tracking(tracking)) == carrier


@pytest.mark.parametrize(("label", "expected"), [
    ("RA 10234 JUAN PEREZ / 8400 NW 25TH ST DORAL", "RA-10234"),
    ("ATTN ra10234 / DORAL FL", "RA-10234"),
    ("MARIA SUITE AB-55012 DORAL", "AB-55012"),
    ("JUAN PEREZ / 8400 NW 25TH ST STE 100 DORAL FL 33198", None),
])
def test_extract_casillero(label, expected):
    assert extract_casillero(label, ["RA", "AB", "CC"]) == expected


# ----------------------------------------------------------------------------- HITL tokens
PAYLOAD = {"customs_value_usd": 95.0, "categories": ["footwear"], "review_reasons": ["value_discrepancy"]}
ARGS = {"tenant_id": "ruta-azul", "package_id": "pkg_1", "action": "apply_valuation"}


def _token(**over):
    kw = {"approval_id": "apr_1", "payload": PAYLOAD, "approver": "ana", **ARGS, **over}
    return mint_token("k1", **kw)


def test_token_round_trip():
    ok, why, claims = verify_token("k1", _token(), payload=PAYLOAD, **ARGS)
    assert ok and why == "ok" and claims.approver == "ana"


@pytest.mark.parametrize(("token", "key", "payload", "args", "reason"), [
    (None, "k1", PAYLOAD, ARGS, "required"),
    ("garbage", "k1", PAYLOAD, ARGS, "malformed"),
    ("SET", "other-key", PAYLOAD, ARGS, "signature"),
    ("SET", "k1", {**PAYLOAD, "customs_value_usd": 9.0}, ARGS, "payload differs"),
    ("SET", "k1", PAYLOAD, {**ARGS, "package_id": "pkg_2"}, "different"),
    ("SET", "k1", PAYLOAD, {**ARGS, "action": "create_billing_invoice"}, "different"),
    ("EXPIRED", "k1", PAYLOAD, ARGS, "expired"),
])
def test_token_rejections(token, key, payload, args, reason):
    tok = {"SET": _token(), "EXPIRED": _token(ttl_s=-1)}.get(token, token)
    ok, why, _ = verify_token(key, tok, payload=payload, **args)
    assert not ok and reason in why


def test_token_signature_covers_claims():
    body, sig = _token().split(".")
    forged = body[:-2] + ("AA" if body[-2:] != "AA" else "BB") + "." + sig
    assert not verify_token("k1", forged, payload=PAYLOAD, **ARGS)[0]


# ----------------------------------------------------------------------------- event bus
async def test_memory_bus_retries_then_dead_letters():
    bus = MemoryEventBus(max_attempts=3)
    seen: dict[str, int] = {}

    async def handler(msg):
        seen[msg["id"]] = seen.get(msg["id"], 0) + 1
        if msg["id"] == "poison" or (msg["id"] == "flaky" and seen["flaky"] < 2):
            raise RuntimeError("boom")

    bus.subscribe("t", handler, concurrency=4)
    await bus.start()
    for i in ("ok", "flaky", "poison"):
        await bus.publish("t", {"id": i})
    await asyncio.wait_for(bus.drain(), 5)
    await bus.stop()
    assert seen == {"ok": 1, "flaky": 2, "poison": 3}
    assert [d["message"]["id"] for d in bus.dead_letters] == ["poison"]


async def test_unsubscribed_topic_is_fire_and_forget():
    bus = MemoryEventBus()
    await bus.publish("run.events", {"x": 1})
    assert bus.published["run.events"] == 1


def test_pubsub_push_requires_oidc_on_gcp(monkeypatch):
    from cargamesh_common.auth import verify_pubsub_push
    from cargamesh_common.settings import get_settings

    assert verify_pubsub_push(None)[0]  # local: the in-memory bus never uses push
    monkeypatch.setenv("APP_ENV", "gcp")
    get_settings.cache_clear()
    try:
        assert verify_pubsub_push(None) == (False, "missing bearer token")
        assert not verify_pubsub_push("Bearer x")[0]  # not configured -> refuse
    finally:
        monkeypatch.delenv("APP_ENV")
        get_settings.cache_clear()
