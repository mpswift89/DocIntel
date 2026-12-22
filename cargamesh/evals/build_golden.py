"""Build the golden dataset (evals/golden/cases.jsonl): 50 DR-courier edge cases.

Every case carries its own CRM fixtures (client, pre-alerta, related packages), the warehouse scan, the
expected pipeline outcome and, where a human is involved, the reviewer decision to replay.

Money expectations come from an INDEPENDENT oracle below (plain Decimal arithmetic written separately from
cargamesh_common.pricing) so the evals catch regressions in the pricing code instead of echoing it.

    uv run python evals/build_golden.py
"""

from __future__ import annotations

import json
import math
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent

RATE = {  # mirrors data/seed/rate_cards.json (asserted at eval time)
    "ruta-azul": dict(rate=2.25, min_lb=1, div=166, fuel=0.08, handling=1.50, ins=0.015, ins_min=100),
    "ambar-box": dict(rate=2.50, min_lb=1, div=166, fuel=0.06, handling=2.00, ins=0.0, ins_min=100),
    "coral-cargo": dict(rate=2.75, min_lb=1, div=139, fuel=0.10, handling=1.00, ins=0.02, ins_min=150),
}
CAT = {  # category -> (arancel, isc, itbis_exempt) mirrors data/seed/tariff_rules.json
    "apparel": (0.20, 0, False), "footwear": (0.20, 0, False), "electronics": (0.08, 0, False),
    "computers": (0.0, 0, False), "books": (0.0, 0, True), "perfume": (0.20, 0.10, False),
    "cosmetics": (0.14, 0, False), "toys": (0.20, 0, False), "home_kitchen": (0.14, 0, False),
    "mobile_phones": (0.0, 0, False), "supplements": (0.14, 0, False), "medications": (0.0, 0, True),
}
PREFIX = {"ruta-azul": "RA", "ambar-box": "AB", "coral-cargo": "CC"}


def r2(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def oracle(tenant: str, weight: float, dims: tuple[float, float, float] | None, lines: list[tuple[float, str]]):
    """Independent re-implementation of billable weight + DR duties + courier billing."""
    rc = RATE[tenant]
    D = lambda v: Decimal(str(v))  # noqa: E731
    vol = Decimal(0)
    if dims:
        vol = r2(D(dims[0]) * D(dims[1]) * D(dims[2]) / D(rc["div"]))
    billable = math.ceil(float(max(D(weight), vol, D(rc["min_lb"]))) - 1e-9)
    freight = r2(D(billable) * D(rc["rate"]))
    customs = sum((D(v) for v, _ in lines), Decimal(0))
    ar = isc = itb = Decimal(0)
    if customs > 200:
        for v, cat in lines:
            a, i, ex = CAT[cat]
            base = D(v) + freight * D(v) / customs
            x_ar = base * D(a)
            x_isc = (base + x_ar) * D(i)
            x_itb = Decimal(0) if ex else (base + x_ar + x_isc) * Decimal("0.18")
            ar, isc, itb = ar + x_ar, isc + x_isc, itb + x_itb
    duties = r2(ar) + r2(isc) + r2(itb)
    fuel = r2(freight * D(rc["fuel"]))
    ins = r2(customs * D(rc["ins"])) if rc["ins"] and customs > rc["ins_min"] else Decimal(0)
    services = freight + fuel + D(rc["handling"]) + ins
    total = services + r2(services * Decimal("0.18")) + duties
    return {"billable_lb": float(billable), "customs_value_usd": float(r2(customs)), "duties_usd": float(duties),
            "billing_total_usd": float(r2(total)), "de_minimis": customs <= 200}


# ------------------------------------------------------------------ invoice text helpers
def inv_clean(merchant: str, lines: list[tuple[int, str, float]], *, discount=0.0, tax_rate=0.07, shipping=0.0) -> str:
    sub = round(sum(q * p for q, _, p in lines), 2)
    tax = round((sub - discount) * tax_rate, 2)
    out = ["Order Confirmation", f"Sold by: {merchant}", "Order #112-5550000-0001", "Order Date: 12/10/2026", ""]
    out += [f"{q} x {d:<38} ${q * p:,.2f}" for q, d, p in lines]
    out += ["", f"Item(s) Subtotal: ${sub:,.2f}"]
    if shipping:
        out.append(f"Shipping & Handling: ${shipping:,.2f}")
    if discount:
        out.append(f"Promotion Applied: -${discount:,.2f}")
    out += [f"Estimated tax to be collected: ${tax:,.2f}", f"Order Total: ${sub - discount + tax + shipping:,.2f}",
            "", "Payment: Visa ending in 4242"]
    return "\n".join(out)


def inv_table(merchant: str, lines: list[tuple[int, str, float]]) -> str:
    sub = round(sum(q * p for q, _, p in lines), 2)
    out = ["COMMERCIAL INVOICE", f"Merchant: {merchant}", "Invoice No: INV-77-0001", "",
           "Qty  Description                          Unit       Total"]
    out += [f"{q:<4} {d:<36} {p:>8.2f}  {q * p:>9.2f}" for q, d, p in lines]
    out += [f"Subtotal {sub:>52.2f}", f"Sales Tax {sub * 0.07:>51.2f}", f"TOTAL {sub * 1.07:>55.2f}"]
    return "\n".join(out)


def comma(x: float) -> str:
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def inv_ocr(merchant: str, lines: list[tuple[int, str, float]]) -> str:
    sub = round(sum(q * p for q, _, p in lines), 2)
    out = [merchant.upper().replace("O", "0", 1) + "  -- receipt", "0rder# 555-0001", ""]
    for q, d, p in lines:
        out.append(f"{d} Qty: {q} @ {comma(p)}" if q > 1 else f"{d} .... {comma(p)}")
    tax = round(sub * 0.07, 2)
    out += [f"SUBT0TAL {comma(sub)}", f"TAX {comma(tax)}", f"T0TAL {comma(sub + tax)}"]
    return "\n".join(out)


def inv_eur(merchant: str, lines: list[tuple[int, str, float]]) -> str:
    sub = round(sum(q * p for q, _, p in lines), 2)
    out = [merchant, "Factura / Invoice 2026-0042", "Moneda: EUR", ""]
    out += [f"{q} x {d}   {comma(q * p)} €" for q, d, p in lines]
    out += [f"Subtotal {comma(sub)} €", f"IVA {comma(sub * 0.21)} €", f"Total {comma(sub * 1.21)} €"]
    return "\n".join(out)


# ------------------------------------------------------------------ case builder
_TRACK = {"ups": lambda n: f"1Z999AA1{n:010d}", "usps": lambda n: f"9400{n:018d}", "fedex": lambda n: f"77{n:010d}",
          "amazon": lambda n: f"TBA{n:012d}", "dhl": lambda n: f"{n + 3_000_000_000:010d}"}


def case(n: int, title: str, tags: list[str], *, tenant="ruta-azul", carrier="amazon", weight=1.5,
         dims=(10.0, 8.0, 4.0), label=None, description="", merchant="ShopMart Online (demo)", declared=None,
         invoice=None, prealert=True, prealert_client=None, related=(), extra_packages=(), expect=None,
         decision=None, money_lines=None, client_name="Eval Client") -> dict:
    tracking = _TRACK[carrier](900000 + n)
    cid = f"cl_eval_{n:03d}"
    cas = f"{PREFIX[tenant]}-9{n:04d}"
    fixtures = {"clients": [{"id": cid, "casillero": cas, "name": f"{client_name} {n:03d}", "email": f"eval{n}@example.com",
                             "phone": "809-555-0100", "cedula": "000-0000000-0", "tier": "standard"}],
                "prealerts": [], "packages": []}
    if prealert:
        fixtures["prealerts"].append({"id": f"pa_eval_{n:03d}", "client_id": prealert_client or cid, "tracking": tracking,
                                      "merchant": merchant, "declared_value_usd": declared, "description": description,
                                      "invoice_text": invoice})
    if prealert_client and prealert_client != cid:
        fixtures["clients"].append({"id": prealert_client, "casillero": f"{PREFIX[tenant]}-8{n:04d}", "name": f"Other {n}",
                                    "email": "", "phone": "", "cedula": "", "tier": "standard"})
    for j, (value, hours_ago, rel_merchant) in enumerate(related):
        fixtures["packages"].append({
            "id": f"pkg_eval_{n:03d}_{j}", "tracking": f"TBA{(800000 + n * 10 + j):012d}", "carrier": "amazon",
            "client_id": cid, "casillero": cas, "status": "ready_for_dispatch", "merchant": rel_merchant,
            "description": "earlier order", "weight_lb": 1.0, "customs_value_usd": value, "invoice_value_usd": value,
            "declared_value_usd": value, "categories": ["apparel"],
            "received_hours_ago": hours_ago})
    for p in extra_packages:
        fixtures["packages"].append({**p, "tracking": tracking, "client_id": cid, "casillero": cas})
    scan = {"tracking": tracking, "weight_lb": weight, "length_in": dims[0] if dims else None,
            "width_in": dims[1] if dims else None, "height_in": dims[2] if dims else None,
            "consignee_label": label if label is not None else f"{cas.replace('-', ' ')} EVAL CLIENT / 8400 NW 25TH ST DORAL FL",
            "description": description, "merchant": merchant}
    exp = dict(expect or {})
    exp.setdefault("carrier", carrier)
    if money_lines is not None:
        exp.update(oracle(tenant, weight, dims, money_lines))
    return {"id": f"GC{n:02d}", "title": title, "tags": tags, "tenant_id": tenant, "fixtures": fixtures, "scan": scan,
            "expect": exp, "decision": decision}


def build() -> list[dict]:
    C = []
    ok = {"status": "completed", "outcome": "billed", "review_reasons": []}
    # ---------------- straight-through
    C.append(case(1, "Clean Amazon-style apparel under de minimis", ["clean", "de_minimis"], description="Cotton T-Shirt",
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Cotton Crew T-Shirt 3-Pack", 45.00)]), declared=45.0,
                  expect={**ok, "categories": ["apparel"]}, money_lines=[(45.00, "apparel")]))
    C.append(case(2, "Two-category table invoice", ["clean", "multi_line"], carrier="ups",
                  invoice=inv_table("Gadget Depot (demo)", [(1, "Wireless Earbuds Pro", 79.99), (1, "LEGO Classic Building Blocks", 40.00)]),
                  declared=119.99, expect={**ok, "categories": ["electronics", "toys"]},
                  money_lines=[(79.99, "electronics"), (40.00, "toys")]))
    C.append(case(3, "USPS tracking + books", ["carrier", "books"], carrier="usps", description="Hardcover Novel",
                  invoice=inv_clean("Libros Unidos (demo)", [(2, "Hardcover Novel Bestseller", 18.50)]), declared=37.0,
                  expect={**ok, "categories": ["books"]}, money_lines=[(37.00, "books")]))
    C.append(case(4, "FedEx + discount reduces customs value", ["carrier", "discount"], carrier="fedex",
                  invoice=inv_clean("Glow Beauty Co (demo)", [(1, "Hydrating Face Serum", 50.0), (1, "Matte Lipstick Set", 30.0)], discount=10.0),
                  declared=70.0, expect={**ok, "categories": ["cosmetics"]},
                  money_lines=[(43.75, "cosmetics"), (26.25, "cosmetics")]))
    C.append(case(5, "DHL 10-digit tracking footwear", ["carrier"], carrier="dhl", weight=3.0,
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Running Shoes Revolution 7", 89.99)]), declared=89.99,
                  expect={**ok, "categories": ["footwear"]}, money_lines=[(89.99, "footwear")]))
    C.append(case(6, "Messy label 'ATTN ra9xxxx'", ["label"], label="ATTN ra90006 EVAL / 8400 NW 25TH ST DORAL",
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Yoga Mat Non-Slip", 25.0)]), declared=25.0,
                  expect={**ok, "categories": ["sporting_goods"]}))
    C.append(case(7, "Label 'SUITE RA-9xxxx'", ["label"], label="EVAL CLIENT SUITE RA-90007 DORAL FL",
                  invoice=inv_clean("Casa & Cocina Outlet (demo)", [(1, "Bed Sheets Queen Set", 35.0)]), declared=35.0,
                  expect={**ok, "categories": ["home_kitchen"]}))
    C.append(case(8, "Exactly US$200.00 is still de minimis", ["de_minimis", "boundary"], weight=2.0,
                  invoice=inv_clean("Moda Express USA (demo)", [(2, "Slim Fit Denim Jeans", 100.00)]), declared=200.0,
                  expect={**ok, "categories": ["apparel"]}, money_lines=[(200.00, "apparel")]))
    C.append(case(9, "US$200.01 is dutiable (whole value taxed)", ["de_minimis", "boundary", "duties"], weight=2.0,
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Slim Fit Denim Jeans", 200.01)]), declared=200.01,
                  expect={**ok, "categories": ["apparel"]}, money_lines=[(200.01, "apparel")]))
    C.append(case(10, "Dutiable electronics 8% arancel", ["duties"], weight=12.0, dims=(30, 20, 8),
                  invoice=inv_table("Gadget Depot (demo)", [(1, "Bluetooth Speaker Waterproof", 350.00)]), declared=350.0,
                  expect={**ok, "categories": ["electronics"]}, money_lines=[(350.00, "electronics")]))
    C.append(case(11, "Laptop: 0% arancel, ITBIS only, insurance", ["duties", "insurance"], weight=6.0, dims=(18, 12, 4),
                  invoice=inv_clean("Gadget Depot (demo)", [(1, "Laptop 15.6in Core i7 16GB", 699.00)]), declared=699.0,
                  expect={**ok, "categories": ["computers"]}, money_lines=[(699.00, "computers")]))
    C.append(case(12, "Books above de minimis: exempt from arancel and ITBIS", ["duties", "itbis_exempt"], weight=8.0,
                  invoice=inv_table("Libros Unidos (demo)", [(2, "College Textbook Biology", 125.00)]), declared=250.0,
                  expect={**ok, "categories": ["books"]}, money_lines=[(250.00, "books")]))
    C.append(case(13, "Perfume: arancel + ISC + ITBIS", ["duties", "isc"], weight=1.5,
                  invoice=inv_clean("Glow Beauty Co (demo)", [(2, "Eau de Parfum 100ml", 130.00)]), declared=260.0,
                  expect={**ok, "categories": ["perfume"]}, money_lines=[(260.00, "perfume")]))
    C.append(case(14, "Volumetric weight beats actual weight", ["billing", "volumetric"], weight=2.0, dims=(24, 18, 16),
                  invoice=inv_clean("ToyVerse (demo)", [(1, "Plush Teddy Bear Giant", 28.00)]), declared=28.0,
                  expect={**ok, "categories": ["toys"]}, money_lines=[(28.00, "toys")]))
    C.append(case(15, "Coral Cargo rate card (divisor 139, 2% insurance)", ["tenant", "billing"], tenant="coral-cargo",
                  weight=4.0, dims=(14, 10, 8),
                  invoice=inv_clean("Casa & Cocina Outlet (demo)", [(1, "Air Fryer 5.8 Qt", 160.00)]), declared=160.0,
                  expect={**ok, "categories": ["home_kitchen"]}, money_lines=[(160.00, "home_kitchen")]))
    C.append(case(16, "Ámbar Box rate card (no insurance)", ["tenant", "billing"], tenant="ambar-box", weight=3.2,
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Leather Ankle Boots", 120.00)]), declared=120.0,
                  expect={**ok, "categories": ["footwear"]}, money_lines=[(120.00, "footwear")]))
    C.append(case(17, "EUR invoice converted under de minimis", ["fx"],
                  invoice=inv_eur("EuroStyle Boutique (demo)", [(1, "Women's Summer Dress", 150.00)]), declared=162.0,
                  expect={**ok, "categories": ["apparel"], "customs_value_usd": 162.00, "de_minimis": True}))
    C.append(case(18, "EUR invoice that crosses de minimis after FX", ["fx", "duties"],
                  invoice=inv_eur("EuroStyle Boutique (demo)", [(1, "Zip Hoodie Sweatshirt", 200.00)]), declared=216.0,
                  expect={**ok, "categories": ["apparel"]}, money_lines=[(216.00, "apparel")]))
    C.append(case(19, "OCR invoice with decimal commas and T0TAL", ["messy", "ocr"],
                  invoice=inv_ocr("Gadget Depot (demo)", [(1, "Wireless Earbuds Pro", 64.90), (2, "USB-C Charger 65W", 19.95)]),
                  declared=104.80, expect={**ok, "categories": ["electronics"]},
                  money_lines=[(64.90, "electronics"), (39.90, "electronics")]))
    C.append(case(20, "OCR thousands separator 1.234,56", ["messy", "ocr", "duties"], weight=5.0,
                  invoice=inv_ocr("Gadget Depot (demo)", [(1, "Smart TV 55 inch 4K", 1234.56)]), declared=1234.56,
                  expect={**ok, "categories": ["electronics"]}, money_lines=[(1234.56, "electronics")]))
    C.append(case(21, "Split-line receipt (item / qty-price on next line)", ["messy"],
                  invoice="FitShop (demo)\nReceipt 4411\n\nItem: Adjustable Dumbbells Pair\n   1   99.00   99.00\n"
                          "Item: Resistance Bands Set\n   2   12.50   25.00\n\nSubtotal: 124.00\nTax: 8.68\nTotal: 132.68",
                  declared=124.0, expect={**ok, "categories": ["sporting_goods"], "customs_value_usd": 124.0}))
    C.append(case(22, "Customs value excludes US sales tax and shipping", ["valuation"],
                  invoice=inv_clean("Casa & Cocina Outlet (demo)", [(1, "Blender Professional 1200W", 89.00)], shipping=12.99, tax_rate=0.07),
                  declared=89.0, expect={**ok, "categories": ["home_kitchen"], "customs_value_usd": 89.00}))
    C.append(case(23, "Ambiguous '3 x item $24' resolved by subtotal", ["messy", "qty"],
                  invoice="Sold by: Moda Express USA (demo)\n3 x Athletic Socks 6-Pack   $24.00\nSubtotal: $24.00\nTotal: $25.68",
                  declared=24.0, expect={**ok, "categories": ["apparel"], "customs_value_usd": 24.00}))
    C.append(case(24, "Coupon on its own negative line", ["discount", "messy"],
                  invoice="Merchant: ToyVerse (demo)\nLEGO Classic Building Blocks   45.00\nCoupon SAVE5   -5.00\n"
                          "Subtotal 45.00\nTax 2.80\nTotal 42.80",
                  declared=40.0, expect={**ok, "categories": ["toys"], "customs_value_usd": 40.00}))
    # ---------------- holds
    held = {"status": "held", "outcome": "held"}
    C.append(case(25, "No casillero on the label", ["hold", "label"], label="EVAL CLIENT / 8400 NW 25TH ST DORAL FL",
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Yoga Mat", 20.0)]), declared=20.0,
                  expect={**held, "hold_reason": "unidentified_consignee"}))
    C.append(case(26, "Casillero that does not exist", ["hold", "label"], label="RA 99999 SOMEONE / DORAL FL",
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Yoga Mat", 20.0)]), declared=20.0,
                  expect={**held, "hold_reason": "unidentified_consignee"}))
    C.append(case(27, "No pre-alert and no invoice", ["hold", "no_invoice"], prealert=False,
                  expect={**held, "hold_reason": "no_invoice"}))
    C.append(case(28, "Pre-alert without invoice, declared ≤ de minimis → proceed", ["declared_only"], declared=150.0,
                  description="Cotton Crew T-Shirt 3-Pack", invoice=None,
                  expect={**ok, "categories": ["apparel"], "customs_value_usd": 150.0}))
    C.append(case(29, "Pre-alert without invoice, declared above de minimis → hold", ["hold", "no_invoice"], declared=350.0,
                  description="Bluetooth speaker", invoice=None, expect={**held, "hold_reason": "no_invoice"}))
    C.append(case(30, "Unreadable invoice scan", ["hold", "messy"],
                  invoice="#### ## ######\n~~ scan error ~~\nth@nk y0u\npage 1 of 1", declared=60.0,
                  expect={**held, "hold_reason": "invoice_unreadable"}))
    C.append(case(31, "Prohibited: ammunition", ["hold", "prohibited"],
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Ammunition 9mm Box 50 Rounds", 32.0)]), declared=32.0,
                  expect={**held, "hold_reason": "prohibited_item"}))
    C.append(case(32, "Prohibited item hidden in a mixed order", ["hold", "prohibited", "multi_line"],
                  invoice=inv_table("ShopMart Online (demo)", [(1, "Cotton Crew T-Shirt", 15.0), (1, "Pistol Grip Replacement Glock", 45.0)]),
                  declared=60.0, expect={**held, "hold_reason": "prohibited_item"}))
    C.append(case(33, "Invalid scan (zero weight)", ["hold", "scan"], weight=0.0,
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Yoga Mat", 20.0)]), declared=20.0,
                  expect={**held, "hold_reason": "invalid_scan"}))
    C.append(case(34, "Duplicate scan of an already-billed package", ["duplicate"],
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Yoga Mat", 20.0)]), declared=20.0,
                  extra_packages=[{"id": "pkg_eval_034_dup", "carrier": "amazon", "status": "ready_for_dispatch",
                                   "merchant": "ShopMart Online (demo)", "description": "Yoga Mat", "weight_lb": 1.5,
                                   "received_hours_ago": 72}],
                  expect={"status": "completed", "outcome": "duplicate_scan", "review_reasons": []}))
    # ---------------- human-in-the-loop
    appr = {"decision": "approve", "approver": "eval-reviewer", "comment": "documents verified"}
    hitl_ok = {"status": "awaiting_approval", "after_decision": {"status": "completed", "outcome": "billed_with_approval"}}
    C.append(case(35, "Supplements are restricted → approve", ["hitl", "restricted"], weight=6.0,
                  invoice=inv_clean("FitFuel Nutrition (demo)", [(1, "Whey Protein Powder 5lb", 59.99)]), declared=59.99,
                  expect={**hitl_ok, "review_reasons": ["restricted_item"], "categories": ["supplements"]}, decision=appr))
    C.append(case(36, "Power bank restricted → reviewer rejects", ["hitl", "restricted", "reject"],
                  invoice=inv_clean("Gadget Depot (demo)", [(1, "Power Bank 20000mAh Lithium", 39.99)]), declared=39.99,
                  expect={"status": "awaiting_approval", "review_reasons": ["restricted_item"], "categories": ["batteries_lithium"],
                          "after_decision": {"status": "held", "outcome": "rejected", "hold_reason": "rejected_by_reviewer"}},
                  decision={"decision": "reject", "approver": "eval-reviewer", "comment": "no DG declaration"}))
    C.append(case(37, "Medications restricted (ITBIS exempt)", ["hitl", "restricted"],
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Ibuprofen 200mg Tablets 500ct", 18.99)]), declared=18.99,
                  expect={**hitl_ok, "review_reasons": ["restricted_item"], "categories": ["medications"]}, decision=appr))
    C.append(case(38, "Drone restricted", ["hitl", "restricted"], weight=2.5,
                  invoice=inv_clean("Gadget Depot (demo)", [(1, "Mini Drone 4K Camera Quadcopter", 149.00)]), declared=149.0,
                  expect={**hitl_ok, "review_reasons": ["restricted_item"], "categories": ["drones"]}, decision=appr))
    C.append(case(39, "Commercial quantity: 12 identical shirts", ["hitl", "commercial"], weight=6.0,
                  invoice=inv_table("Moda Express USA (demo)", [(12, "Polo Shirt Navy", 9.50)]), declared=114.0,
                  expect={**hitl_ok, "review_reasons": ["commercial_quantity"], "categories": ["apparel"]}, decision=appr))
    C.append(case(40, "Customs value above US$2,000 is commercial", ["hitl", "commercial", "high_value"], weight=7.0,
                  invoice=inv_clean("Gadget Depot (demo)", [(1, "Laptop 16in Workstation RTX", 2499.00)]), declared=2499.0,
                  expect={**hitl_ok, "review_reasons": ["commercial_quantity", "high_value_bill"], "categories": ["computers"]},
                  decision=appr))
    C.append(case(41, "High-value bill (65in TV) needs approval", ["hitl", "high_value"], weight=62.0, dims=(62, 38, 8),
                  invoice=inv_clean("Gadget Depot (demo)", [(1, "65 inch OLED Smart TV", 1299.99)]), declared=1299.99,
                  expect={**hitl_ok, "review_reasons": ["high_value_bill"], "categories": ["electronics"]}, decision=appr,
                  money_lines=[(1299.99, "electronics")]))
    C.append(case(42, "Invoice > declared (under-declared pre-alert)", ["hitl", "valuation"],
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Leather Ankle Boots", 120.00)]), declared=50.0,
                  expect={**hitl_ok, "review_reasons": ["value_discrepancy"], "customs_value_usd": 120.0}, decision=appr))
    C.append(case(43, "Reviewer overrides the customs value", ["hitl", "valuation", "override"],
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Leather Ankle Boots", 120.00)]), declared=50.0,
                  expect={"status": "awaiting_approval", "review_reasons": ["value_discrepancy"],
                          "after_decision": {"status": "completed", "outcome": "billed_with_approval", "customs_value_usd": 95.0,
                                             "review_reasons": ["value_discrepancy", "value_override"]}},
                  decision={**appr, "customs_value_override_usd": 95.0}))
    C.append(case(44, "Totals-only invoice → low extraction confidence", ["hitl", "messy"], description="Hydrating Face Serum",
                  invoice="Glow Beauty Co (demo)\nOrder 675-1\nThank you for your purchase!\nTax: $2.99\nOrder Total: $45.75",
                  declared=42.76, expect={**hitl_ok, "review_reasons": ["low_invoice_confidence"], "customs_value_usd": 42.76},
                  decision=appr))
    C.append(case(45, "Vague line item → low classification confidence", ["hitl", "classification"],
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Misc gift surprise box", 30.00)]), declared=30.0,
                  expect={**hitl_ok, "review_reasons": ["low_classification_confidence"], "categories": ["general"]},
                  decision=appr))
    C.append(case(46, "Split shipment (fraccionamiento) same merchant 48h", ["hitl", "split"],
                  merchant="Moda Express USA (demo)", related=[(150.0, 48, "Moda Express USA (demo)")],
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Zip Hoodie Sweatshirt", 120.00)]), declared=120.0,
                  expect={**hitl_ok, "review_reasons": ["split_shipment_suspected"]}, decision=appr))
    C.append(case(47, "Related package from a different merchant is not a split", ["split", "negative_control"],
                  merchant="Moda Express USA (demo)", related=[(150.0, 24, "Gadget Depot (demo)")],
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Zip Hoodie Sweatshirt", 120.00)]), declared=120.0,
                  expect={**ok, "categories": ["apparel"]}))
    C.append(case(48, "Related package older than 72h is not a split", ["split", "negative_control"],
                  merchant="Moda Express USA (demo)", related=[(150.0, 120, "Moda Express USA (demo)")],
                  invoice=inv_clean("Moda Express USA (demo)", [(1, "Zip Hoodie Sweatshirt", 120.00)]), declared=120.0,
                  expect={**ok, "categories": ["apparel"]}))
    C.append(case(49, "Restricted AND under-declared (multiple reasons)", ["hitl", "restricted", "valuation"],
                  invoice=inv_clean("FitFuel Nutrition (demo)", [(2, "Multivitamin Gummies 180ct", 24.00)]), declared=20.0,
                  expect={**hitl_ok, "review_reasons": ["restricted_item", "value_discrepancy"], "categories": ["supplements"]},
                  decision=appr))
    C.append(case(50, "Pre-alert filed by another client is ignored → no invoice", ["hold", "prealert"],
                  prealert_client="cl_eval_other_050", declared=80.0,
                  invoice=inv_clean("ShopMart Online (demo)", [(1, "Yoga Mat", 80.0)]),
                  expect={**held, "hold_reason": "no_invoice"}))
    return C


def main() -> None:
    cases = build()
    (HERE / "golden").mkdir(exist_ok=True)
    with (HERE / "golden" / "cases.jsonl").open("w", encoding="utf-8") as fh:
        for c in cases:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    print(f"wrote {len(cases)} golden cases")


if __name__ == "__main__":
    main()
