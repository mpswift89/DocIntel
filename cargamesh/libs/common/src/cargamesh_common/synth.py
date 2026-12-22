"""Synthetic data factory: Dominican courier clients, Miami warehouse scans, pre-alertas and
commercial invoices (clean and messy). Deterministic for a given seed.

All people, merchants and companies are fictional; phone numbers use the 555 range and e-mails
use example.com.
"""

from __future__ import annotations

import random
import string
from datetime import UTC, datetime, timedelta
from typing import Any

FIRST = ["María", "José", "Juan", "Ana", "Luis", "Carmen", "Pedro", "Rosa", "Miguel", "Yudelka", "Ramón",
         "Altagracia", "Francisco", "Mercedes", "Rafael", "Yokasta", "Manuel", "Esperanza", "Wilson", "Yaneris",
         "Héctor", "Dulce", "Freddy", "Margarita", "Danilo", "Leidy", "Starlin", "Nathalie", "Joel", "Yohanna"]
LAST = ["Pérez", "Rodríguez", "Martínez", "Santos", "Reyes", "Jiménez", "Peña", "Rosario", "Almonte", "Báez",
        "Vargas", "De la Cruz", "Castillo", "Polanco", "Tavárez", "Guzmán", "Mejía", "Núñez", "Paulino", "Batista"]

MERCHANTS = {
    "general": "ShopMart Online (demo)",
    "electronics": "Gadget Depot (demo)",
    "nutrition": "FitFuel Nutrition (demo)",
    "fashion": "Moda Express USA (demo)",
    "auto": "AutoPartes Direct (demo)",
    "home": "Casa & Cocina Outlet (demo)",
    "books": "Libros Unidos (demo)",
    "toys": "ToyVerse (demo)",
    "beauty": "Glow Beauty Co (demo)",
    "eu": "EuroStyle Boutique (demo)",
}

# description, category, (min,max price USD), (min,max lb), merchant key
CATALOG: list[tuple[str, str, tuple[float, float], tuple[float, float], str]] = [
    ("Cotton Crew T-Shirt 3-Pack", "apparel", (18, 30), (0.8, 1.5), "fashion"),
    ("Slim Fit Denim Jeans", "apparel", (35, 70), (1.2, 2.0), "fashion"),
    ("Women's Summer Dress", "apparel", (25, 60), (0.6, 1.2), "fashion"),
    ("Zip Hoodie Sweatshirt", "apparel", (30, 55), (1.2, 2.2), "fashion"),
    ("Running Shoes Revolution 7", "footwear", (55, 90), (2.0, 3.2), "fashion"),
    ("Leather Ankle Boots", "footwear", (70, 140), (3.0, 4.5), "fashion"),
    ("Kids Sneakers Light-Up", "footwear", (30, 50), (1.5, 2.2), "fashion"),
    ("Wireless Earbuds Pro", "electronics", (49, 129), (0.4, 0.8), "electronics"),
    ("Bluetooth Speaker Waterproof", "electronics", (35, 90), (1.0, 2.0), "electronics"),
    ("USB-C Charger 65W", "electronics", (18, 35), (0.3, 0.6), "electronics"),
    ("Smartwatch Fitness Tracker", "electronics", (60, 180), (0.4, 0.9), "electronics"),
    ("Nintendo Switch Controller", "electronics", (45, 70), (0.6, 1.0), "electronics"),
    ("55 inch 4K Smart TV", "electronics", (380, 520), (38, 45), "electronics"),
    ("Unlocked Smartphone 128GB", "mobile_phones", (180, 420), (0.8, 1.3), "electronics"),
    ("Laptop 15.6in Core i7 16GB", "computers", (650, 1100), (5.0, 6.5), "electronics"),
    ("Tablet 10 inch 64GB", "computers", (120, 260), (1.5, 2.2), "electronics"),
    ("Matte Lipstick Set", "cosmetics", (15, 35), (0.3, 0.6), "beauty"),
    ("Hydrating Face Serum", "cosmetics", (20, 45), (0.3, 0.5), "beauty"),
    ("Eau de Parfum 100ml", "perfume", (60, 120), (0.8, 1.2), "beauty"),
    ("Hardcover Novel", "books", (14, 30), (1.0, 2.0), "books"),
    ("College Textbook Biology", "books", (60, 140), (3.0, 4.5), "books"),
    ("LEGO Classic Building Blocks", "toys", (25, 60), (1.5, 3.0), "toys"),
    ("Plush Teddy Bear", "toys", (12, 28), (0.8, 1.5), "toys"),
    ("Yoga Mat Non-Slip", "sporting_goods", (20, 40), (2.0, 3.5), "general"),
    ("Adjustable Dumbbells Pair", "sporting_goods", (90, 180), (25, 40), "general"),
    ("Brake Pads Front Set Toyota Corolla", "auto_parts", (35, 80), (4.0, 7.0), "auto"),
    ("Spark Plug Set Honda Civic", "auto_parts", (20, 45), (0.8, 1.5), "auto"),
    ("Air Fryer 5.8 Qt", "home_kitchen", (60, 110), (10, 14), "home"),
    ("Blender Professional 1200W", "home_kitchen", (70, 130), (8, 11), "home"),
    ("Bed Sheets Queen Set", "home_kitchen", (25, 50), (2.5, 4.0), "home"),
    ("Sterling Silver Necklace", "jewelry_watches", (40, 120), (0.2, 0.4), "general"),
]
RESTRICTED = [
    ("Whey Protein Powder 5lb", "supplements", (45, 75), (5.5, 6.5), "nutrition"),
    ("Multivitamin Gummies 180ct", "supplements", (18, 30), (0.8, 1.2), "nutrition"),
    ("Power Bank 20000mAh Lithium", "batteries_lithium", (25, 50), (0.9, 1.3), "electronics"),
    ("Ibuprofen 200mg Tablets 500ct", "medications", (15, 25), (0.8, 1.2), "general"),
    ("Mini Drone 4K Camera Quadcopter", "drones", (90, 190), (1.5, 2.5), "electronics"),
]
PROHIBITED = [
    ("Ammunition 9mm Box 50 Rounds", "firearms", (25, 40), (1.5, 2.0), "general"),
    ("Pistol Grip Replacement Glock", "firearms", (30, 60), (0.5, 1.0), "general"),
]


def _round(x: float) -> float:
    return round(x + 1e-9, 2)


def fmt_money(x: float, currency: str = "USD", comma_decimal: bool = False) -> str:
    s = f"{x:,.2f}"
    if comma_decimal:
        s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    return s


class Synth:
    def __init__(self, seed: int = 42) -> None:
        self.r = random.Random(seed)

    # -------------------------------------------------------------- identity
    def name(self) -> str:
        return f"{self.r.choice(FIRST)} {self.r.choice(LAST)}"

    def clients(self, tenant: dict[str, Any], n: int, start: int = 10001) -> list[dict[str, Any]]:
        out = []
        for i in range(n):
            name = self.name()
            handle = name.lower().replace(" ", ".").translate(str.maketrans("áéíóúñ", "aeioun"))
            out.append({
                "id": f"cl_{tenant['id']}_{start + i}",
                "tenant_id": tenant["id"],
                "casillero": f"{tenant['casillero_prefix']}-{start + i}",
                "name": name,
                "email": f"{handle}{i}@example.com",
                "phone": f"{self.r.choice(['809', '829', '849'])}-555-{self.r.randint(1000, 9999)}",
                "cedula": f"000-{self.r.randint(1000000, 9999999)}-{self.r.randint(0, 9)}",
                "tier": self.r.choices(["standard", "premium", "business"], [80, 15, 5])[0],
            })
        return out

    def tracking(self, carrier: str | None = None) -> str:
        carrier = carrier or self.r.choices(["amazon", "ups", "usps", "fedex", "dhl"], [40, 20, 20, 15, 5])[0]
        digits = lambda n: "".join(self.r.choices(string.digits, k=n))  # noqa: E731
        if carrier == "ups":
            return "1Z" + "".join(self.r.choices(string.ascii_uppercase + string.digits, k=16))
        if carrier == "usps":
            return "9400" + digits(18)
        if carrier == "fedex":
            return digits(12)
        if carrier == "dhl":
            return digits(10)
        return "TBA" + digits(12)

    def label(self, casillero: str, name: str, messy: bool = False) -> str:
        addr = "8400 NW 25TH ST STE 100 DORAL FL 33198"
        if not messy:
            return f"{casillero.replace('-', ' ')} {name.upper()} / {addr}"
        variant = self.r.choice([
            f"ATTN {casillero.lower().replace('-', '')} {name.split()[0].upper()} {addr}",
            f"{name.upper()} SUITE {casillero} {addr}",
            f"{name.upper()}  #{casillero.replace('-', '')}  {addr}",
        ])
        return variant

    # -------------------------------------------------------------- products
    def item(self, pool: list | None = None, category: str | None = None) -> dict[str, Any]:
        pool = pool or CATALOG
        choices = [p for p in pool if category is None or p[1] == category] or pool
        desc, cat, (pmin, pmax), (wmin, wmax), merchant = self.r.choice(choices)
        return {
            "description": desc, "category": cat, "unit_price": _round(self.r.uniform(pmin, pmax)),
            "unit_weight": round(self.r.uniform(wmin, wmax), 1), "merchant": MERCHANTS[merchant], "qty": 1,
        }

    # -------------------------------------------------------------- invoices
    def invoice(
        self,
        lines: list[dict[str, Any]],
        merchant: str,
        *,
        style: str = "clean",
        discount: float = 0.0,
        tax_rate: float = 0.07,
        shipping: float = 0.0,
        currency: str = "USD",
    ) -> tuple[str, float]:
        """Return (invoice_text, customs_value_in_invoice_currency)."""
        subtotal = _round(sum(line["unit_price"] * line["qty"] for line in lines))
        tax = _round((subtotal - discount) * tax_rate)
        total = _round(subtotal - discount + tax + shipping)
        order = f"{self.r.randint(100, 999)}-{self.r.randint(1000000, 9999999)}"
        date = (datetime.now(UTC) - timedelta(days=self.r.randint(2, 9))).strftime("%m/%d/%Y")
        out: list[str] = []
        if style == "clean":
            out += ["Order Confirmation", f"Sold by: {merchant}", f"Order #{order}", f"Order Date: {date}", "",
                    "Items Ordered                                   Price"]
            for line in lines:
                prefix = f"{line['qty']} x " if line["qty"] > 1 else "1 x "
                out.append(f"{prefix}{line['description']:<40} ${line['unit_price'] * line['qty']:,.2f}")
            out += ["", f"Item(s) Subtotal: ${subtotal:,.2f}"]
            if shipping:
                out.append(f"Shipping & Handling: ${shipping:,.2f}")
            if discount:
                out.append(f"Promotion Applied: -${discount:,.2f}")
            out += [f"Estimated tax to be collected: ${tax:,.2f}", f"Order Total: ${total:,.2f}", "",
                    f"Payment: Visa ending in {self.r.randint(1000, 9999)}  ${total:,.2f}"]
        elif style == "table":
            out += ["COMMERCIAL INVOICE", f"Merchant: {merchant}", f"Invoice No: INV-{order}", f"Date: {date}", "",
                    "Qty  Description                          Unit       Total"]
            for line in lines:
                out.append(f"{line['qty']:<4} {line['description']:<36} {line['unit_price']:>8.2f}  {line['unit_price'] * line['qty']:>9.2f}")
            out += [f"Subtotal {subtotal:>52.2f}"]
            if discount:
                out.append(f"Discount {-discount:>52.2f}")
            out += [f"Sales Tax {tax:>51.2f}"]
            if shipping:
                out.append(f"Shipping {shipping:>52.2f}")
            out.append(f"TOTAL {total:>55.2f}")
        elif style == "ocr":
            ocr = lambda s: s.replace("o", "0", 1) if self.r.random() < 0.5 else s  # noqa: E731
            out += [merchant.upper().replace("O", "0", 1) + "  -- receipt", f"0rder# {order}", ""]
            for line in lines:
                if line["qty"] > 1:
                    out.append(f"{line['description']} Qty: {line['qty']} @ {fmt_money(line['unit_price'], comma_decimal=True)}")
                else:
                    out.append(f"{line['description']} .... {fmt_money(line['unit_price'], comma_decimal=True)}")
            out += [f"SUBT0TAL {fmt_money(subtotal, comma_decimal=True)}"]
            if discount:
                out.append(f"DESCUENT0 -{fmt_money(discount, comma_decimal=True)}")
            out += [f"TAX {fmt_money(tax, comma_decimal=True)}", ocr(f"T0TAL {fmt_money(total, comma_decimal=True)}")]
        elif style == "split":
            out += [merchant, f"Receipt {order}", ""]
            for line in lines:
                out += [f"Item: {line['description']}",
                        f"   {line['qty']}   {line['unit_price']:.2f}   {line['unit_price'] * line['qty']:.2f}"]
            out += ["", f"Subtotal: {subtotal:.2f}"]
            if discount:
                out.append(f"Discount: -{discount:.2f}")
            out += [f"Tax: {tax:.2f}", f"Total: {total:.2f}"]
        elif style == "eur":
            out += [merchant, f"Factura / Invoice {order}", "Moneda: EUR", ""]
            for line in lines:
                out.append(f"{line['qty']} x {line['description']}   {fmt_money(line['unit_price'] * line['qty'], comma_decimal=True)} €")
            out += [f"Subtotal {fmt_money(subtotal, comma_decimal=True)} €"]
            if discount:
                out.append(f"Descuento -{fmt_money(discount, comma_decimal=True)} €")
            out += [f"IVA {fmt_money(tax, comma_decimal=True)} €",
                    f"Total {fmt_money(total, comma_decimal=True)} €"]
        elif style == "totals_only":
            out += [merchant, f"Order {order}", "Thank you for your purchase!", f"Tax: ${tax:,.2f}",
                    f"Order Total: ${total:,.2f}"]
        elif style == "unreadable":
            out += ["#### ## ######", "~~ scan error ~~", "th@nk y0u f0r sh0pping", "page 1 of 1"]
        else:
            raise ValueError(style)
        return "\n".join(out), _round(subtotal - discount)

    # -------------------------------------------------------------- shipments
    def scan(self, tenant_id: str, tracking: str, label: str, items: list[dict], *, received_at: datetime | None = None,
             volumetric: bool = False) -> dict[str, Any]:
        weight = round(sum(i["unit_weight"] * i["qty"] for i in items) + 0.3, 1)
        if volumetric:  # light but bulky box
            dims = (24.0, 18.0, 16.0)
            weight = max(1.5, round(weight / 3, 1))
        else:
            side = max(6.0, round((weight * 166 / 2.0) ** (1 / 3), 0))
            dims = (side, side * 0.8, side * 0.5)
        return {
            "tenant_id": tenant_id, "tracking": tracking, "weight_lb": weight,
            "length_in": round(dims[0], 1), "width_in": round(dims[1], 1), "height_in": round(dims[2], 1),
            "consignee_label": label, "description": ", ".join(i["description"] for i in items)[:120],
            "merchant": items[0]["merchant"],
            "received_at": (received_at or datetime.now(UTC)).isoformat(),
        }

    SCENARIOS = {
        "clean_low": 52, "clean_dutiable": 14, "messy_ocr": 5, "split_lines": 3, "eur_invoice": 2,
        "no_prealert": 4, "unidentified": 2, "restricted": 4, "prohibited": 1, "value_discrepancy": 3,
        "commercial_qty": 2, "high_value": 2, "volumetric": 3, "totals_only": 2, "unreadable": 1,
    }

    def shipment(self, tenant: dict[str, Any], client: dict[str, Any], scenario: str | None = None) -> dict[str, Any]:
        scenario = scenario or self.r.choices(list(self.SCENARIOS), list(self.SCENARIOS.values()))[0]
        tid = tenant["id"]
        tracking = self.tracking()
        style, discount, declared_factor, currency = "clean", 0.0, 1.0, "USD"
        label = self.label(client["casillero"], client["name"], messy=self.r.random() < 0.15)
        items: list[dict[str, Any]]
        if scenario == "clean_dutiable":
            items = [self.item(category=self.r.choice(["electronics", "footwear", "home_kitchen", "computers"]))]
            items[0]["unit_price"] = max(items[0]["unit_price"], 215.0)
            style = self.r.choice(["clean", "table"])
        elif scenario == "restricted":
            items = [self.item(RESTRICTED)]
        elif scenario == "prohibited":
            items = [self.item(PROHIBITED)]
        elif scenario == "commercial_qty":
            items = [self.item(category="apparel")]
            items[0]["qty"] = self.r.randint(8, 15)
            style = "table"
        elif scenario == "high_value":
            items = [self.item(category="electronics")]
            items[0].update(description="65 inch OLED Smart TV", unit_price=1299.99, unit_weight=62.0)
        else:
            n = self.r.choices([1, 2, 3], [60, 30, 10])[0]
            items = [self.item() for _ in range(n)]
            items = [i for i in items if i["category"] not in ("computers", "mobile_phones")] or [self.item(category="apparel")]
            while sum(i["unit_price"] * i["qty"] for i in items) > 190 and len(items) > 1:
                items.pop()
            if sum(i["unit_price"] * i["qty"] for i in items) > 190:
                items[0]["unit_price"] = _round(self.r.uniform(20, 120))
            style = {"messy_ocr": "ocr", "split_lines": "split", "eur_invoice": "eur", "totals_only": "totals_only",
                     "unreadable": "unreadable"}.get(scenario, self.r.choice(["clean", "clean", "table"]))
            if scenario == "eur_invoice":
                currency = "EUR"
                for i in items:
                    i["merchant"] = MERCHANTS["eu"]
        if self.r.random() < 0.2 and style in ("clean", "table", "ocr"):
            discount = _round(min(10.0, sum(i["unit_price"] for i in items) * 0.1))
        if scenario == "value_discrepancy":
            declared_factor = self.r.choice([0.45, 0.55, 0.6])
        merchant = items[0]["merchant"]
        invoice_text, value = self.invoice(items, merchant, style=style, discount=discount,
                                           shipping=self.r.choice([0, 0, 0, 5.99]) if style == "clean" else 0,
                                           currency=currency)
        if scenario == "unidentified":
            label = f"{client['name'].upper()} / 8400 NW 25TH ST DORAL FL 33198"  # no casillero on the label
        scan = self.scan(tid, tracking, label, items, volumetric=scenario == "volumetric")
        prealert = None
        if scenario not in ("no_prealert", "unidentified"):
            prealert = {
                "id": f"pa_{tracking[-10:].lower()}",
                "tenant_id": tid, "client_id": client["id"], "tracking": tracking, "merchant": merchant,
                "declared_value_usd": _round(value * declared_factor * (1.08 if currency == "EUR" else 1.0)),
                "description": items[0]["description"],
                "invoice_text": invoice_text,
                "created_at": (datetime.now(UTC) - timedelta(days=self.r.randint(1, 5))).isoformat(),
            }
        return {"scenario": scenario, "scan": scan, "prealert": prealert}

    def batch(self, tenant: dict[str, Any], clients: list[dict[str, Any]], n: int,
              scenario_weights: dict[str, int] | None = None) -> list[dict[str, Any]]:
        weights = scenario_weights or self.SCENARIOS
        out = []
        for _ in range(n):
            scenario = self.r.choices(list(weights), list(weights.values()))[0]
            out.append(self.shipment(tenant, self.r.choice(clients), scenario))
        return out
