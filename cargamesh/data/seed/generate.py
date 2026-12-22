"""Regenerate all synthetic seed data (deterministic).

    uv run python data/seed/generate.py [--seed 42] [--clients 120] [--batch 250]

Writes:
  clients.json, prealerts.json, packages_history.json   -> loaded by crm-api on first start
  batches/demo_batch.jsonl                              -> warehouse scans for `make demo-batch`
  invoices/clean/*.txt, invoices/messy/*.txt            -> sample commercial invoices
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cargamesh_common.carriers import detect_carrier
from cargamesh_common.synth import Synth

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--clients", type=int, default=120)
    ap.add_argument("--batch", type=int, default=250)
    args = ap.parse_args()

    synth = Synth(args.seed)
    tenants = json.loads((HERE / "tenants.json").read_text("utf-8"))
    clients_by_tenant = {t["id"]: synth.clients(t, args.clients) for t in tenants}
    clients = [c for cs in clients_by_tenant.values() for c in cs]

    # historical, already-billed packages over the past 30 days (dashboard history + split checks)
    history = []
    now = datetime.now(UTC)
    for tenant in tenants:
        for i in range(60):
            client = synth.r.choice(clients_by_tenant[tenant["id"]])
            item = synth.item()
            tracking = synth.tracking()
            received = now - timedelta(days=synth.r.randint(4, 30), hours=synth.r.randint(0, 23))
            value = item["unit_price"]
            history.append({
                "id": f"pkg_hist_{tenant['id']}_{i:03d}", "tenant_id": tenant["id"], "tracking": tracking,
                "carrier": detect_carrier(tracking), "client_id": client["id"], "casillero": client["casillero"],
                "status": "ready_for_dispatch", "merchant": item["merchant"], "description": item["description"],
                "weight_lb": item["unit_weight"], "declared_value_usd": value, "invoice_value_usd": value,
                "customs_value_usd": value, "duties_usd": 0.0, "categories": [item["category"]],
                "billing_total_usd": round(max(1, item["unit_weight"]) * 2.5 * 1.18 + 2, 2),
                "received_at": received.isoformat(),
            })

    # the demo batch for the first tenant (scans + matching pre-alertas)
    demo_tenant = tenants[0]
    batch = synth.batch(demo_tenant, clients_by_tenant[demo_tenant["id"]], args.batch)
    prealerts = [s["prealert"] for s in batch if s["prealert"]]

    (HERE / "clients.json").write_text(json.dumps(clients, ensure_ascii=False, indent=1))
    (HERE / "packages_history.json").write_text(json.dumps(history, ensure_ascii=False, indent=1))
    (HERE / "prealerts.json").write_text(json.dumps(prealerts, ensure_ascii=False, indent=1))
    (HERE / "batches").mkdir(exist_ok=True)
    with (HERE / "batches" / "demo_batch.jsonl").open("w", encoding="utf-8") as fh:
        for s in batch:
            fh.write(json.dumps({"scenario": s["scenario"], **s["scan"]}, ensure_ascii=False) + "\n")

    for kind in ("clean", "messy"):
        (HERE / "invoices" / kind).mkdir(parents=True, exist_ok=True)
    for i, style in enumerate(["clean", "table", "clean", "table", "ocr", "split", "eur", "totals_only", "unreadable"]):
        items = [synth.item() for _ in range(synth.r.randint(1, 3))]
        text, _ = synth.invoice(items, items[0]["merchant"], style=style, discount=5.0 if i % 3 == 0 else 0.0)
        kind = "clean" if style in ("clean", "table") else "messy"
        (HERE / "invoices" / kind / f"{i:02d}_{style}.txt").write_text(text + "\n", encoding="utf-8")

    scen: dict[str, int] = {}
    for s in batch:
        scen[s["scenario"]] = scen.get(s["scenario"], 0) + 1
    print(json.dumps({"clients": len(clients), "history": len(history), "prealerts": len(prealerts),
                      "batch": len(batch), "scenarios": scen}, indent=1))


if __name__ == "__main__":
    main()
