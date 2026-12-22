"""Golden dataset integrity + a fast slice of the benchmark (the full run is `make evals`)."""

from __future__ import annotations

import json
import re
from collections import Counter

import pytest
from cargamesh_evals.runner import CASES, load_cases, personalize, run_eval

ALL = load_cases()


def test_dataset_shape():
    assert len(ALL) >= 45
    ids = [c["id"] for c in ALL]
    assert len(ids) == len(set(ids))
    for c in ALL:
        assert c["scan"]["tracking"] and c["expect"]["status"] in {"completed", "held", "awaiting_approval"}
        if c["expect"]["status"] == "awaiting_approval":
            assert c["decision"] and c["expect"].get("after_decision"), c["id"]
        if c["expect"]["status"] == "held":
            assert c["expect"].get("hold_reason"), c["id"]


def test_dataset_covers_the_risk_surface():
    tags = Counter(t for c in ALL for t in c["tags"])
    for must in ("de_minimis", "hitl", "prohibited", "restricted", "split", "messy", "fx", "label", "negative_control", "reject"):
        assert tags[must] >= 1, must
    statuses = Counter(c["expect"]["status"] for c in ALL)
    assert min(statuses.values()) >= 8


def test_dataset_is_synthetic():
    blob = CASES.read_text("utf-8")
    emails = re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", blob)
    assert emails and all(e.endswith("@example.com") for e in emails)
    assert all("(demo)" in json.dumps(c["scan"]["merchant"]) or not c["scan"]["merchant"] for c in ALL)


def test_personalize_gives_fresh_ids_but_keeps_carrier_format():
    from cargamesh_common.carriers import detect_carrier

    for c in ALL:
        a, b = personalize(c, 1111), personalize(c, 2222)
        assert a["scan"]["tracking"] != b["scan"]["tracking"]
        assert detect_carrier(a["scan"]["tracking"]) == c["expect"]["carrier"], c["id"]


def test_oracle_agrees_with_pricing_code():
    """The golden money values come from an independent oracle; it must agree with cargamesh_common.pricing."""
    from cargamesh_common.domain import ClassifiedItem
    from cargamesh_common.pricing import quote_billing, quote_duties
    from cargamesh_common.rules import load_rate_cards, load_tariff_rules

    rules, cards = load_tariff_rules(), load_rate_cards()
    checked = 0
    for c in ALL:
        e = c["expect"]
        if "duties_usd" not in e or "categories" not in e or len(e["categories"]) != 1:
            continue
        s = c["scan"]
        cat = rules.category(e["categories"][0])
        dims = (s["length_in"], s["width_in"], s["height_in"])
        pre = quote_billing(cards[c["tenant_id"]], weight_lb=s["weight_lb"], length_in=dims[0], width_in=dims[1], height_in=dims[2],
                            customs_value_usd=e["customs_value_usd"], duties_usd=0)
        item = ClassifiedItem(description="x", value_usd=e["customs_value_usd"], category=cat.id, hs_code=cat.hs_code,
                              arancel=cat.arancel, isc=cat.isc, itbis_exempt=cat.itbis_exempt)
        duties = quote_duties([item], rules, freight_usd=pre.freight_usd)
        assert duties.total_duties_usd == pytest.approx(e["duties_usd"], abs=0.011), c["id"]
        checked += 1
    assert checked >= 8


async def test_benchmark_slice_passes():
    rep = await run_eval("local-rules", "inprocess", only={"GC09", "GC20", "GC31", "GC41", "GC43", "GC46", "GC47"}, write=False)
    failures = {c["id"]: c["failures"] for c in rep["cases"] if not c["passed"]}
    assert not failures, failures
    assert rep["summary"]["hitl_precision"] == 1.0 and rep["summary"]["hitl_recall"] == 1.0
