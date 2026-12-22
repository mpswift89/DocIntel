"""CargaMesh eval runner / benchmark.

    uv run cargamesh-evals                                  # hermetic, in-process, LLM_PROFILE=local-rules
    uv run cargamesh-evals --profile local-ollama           # same cases through the Ollama cascade
    uv run cargamesh-evals --compare local-rules,local-ollama
    uv run cargamesh-evals --transport http                 # against the running stack (make dev)
    uv run cargamesh-evals --min-pass-rate 0.95             # CI gate (exit 1 below threshold)

For each golden case: stage CRM fixtures -> run the real agent pipeline (real MCP servers, real CRM API)
-> replay the reviewer decision if the run interrupts -> score every expectation. Reports land in
evals/reports/ (JSON + Markdown); the dashboard reads evals/reports/latest.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
import tempfile
import time
import uuid
from collections import defaultdict
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[3]
CASES = ROOT / "evals" / "golden" / "cases.jsonl"
REPORTS = ROOT / "evals" / "reports"
MONEY = ("customs_value_usd", "duties_usd", "billing_total_usd")


def load_cases(path: Path = CASES, only: set[str] | None = None) -> list[dict[str, Any]]:
    cases = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    return [c for c in cases if not only or c["id"] in only]


def retrack(tracking: str, nonce: int, n: int) -> str:
    """Give each eval run fresh, carrier-valid tracking numbers (so repeated runs never collide)."""
    m = re.match(r"^(.*?)(\d{10})$", tracking)
    return f"{m.group(1)}{nonce % 10_000:04d}{n:06d}" if m else tracking


def personalize(case: dict[str, Any], nonce: int) -> dict[str, Any]:
    c = json.loads(json.dumps(case))
    n = int(c["id"][2:])
    mapping: dict[str, str] = {}

    def tr(t: str, k: int = 0) -> str:
        if t not in mapping:
            mapping[t] = retrack(t, nonce, n * 10 + k)
        return mapping[t]

    # fresh clients + casilleros per run (RA-9NNNN -> RA-<nonce><NNN>) so repeated runs against a persistent CRM
    # never see each other's packages (which would look like split shipments / duplicates)
    digits = f"9{n:04d}"
    new_digits = f"{nonce % 1000:03d}{n:03d}"
    blob = json.dumps(c, ensure_ascii=False)
    other = f"{(nonce + 500) % 1000:03d}{n:03d}"
    # one pass: a second replacement could match inside the digits the first one just wrote (nonce …80)
    blob = re.sub(rf"(?i)(?<=[A-Z])([-_ ]?){digits}\b|8{n:04d}",
                  lambda m: other if m.group(1) is None else m.group(1) + new_digits, blob)
    blob = re.sub(r'"(cl_eval_[a-z0-9_]+?)"', lambda m: f'"{m.group(1)}_{nonce}"', blob)
    c = json.loads(blob)
    c["scan"]["tracking"] = tr(c["scan"]["tracking"])
    for p in c["fixtures"]["prealerts"]:
        p["tracking"] = tr(p["tracking"])
        p["id"] = f"{p['id']}_{nonce}"
    for k, p in enumerate(c["fixtures"]["packages"], start=1):
        p["tracking"] = tr(p["tracking"], k)
        p["id"] = f"{p['id']}_{nonce}"
        # The dataset stores ages, not dates: a fixed date would drift out of the split-shipment window.
        if (hours := p.pop("received_hours_ago", None)) is not None:
            p["received_at"] = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    return c


# --------------------------------------------------------------------------- environments
class Harness:
    """Owns the CRM + MCP + engine for one eval run (in-process or against live services)."""

    def __init__(self, profile: str, transport: str) -> None:
        self.profile, self.transport = profile, transport
        self.stack = AsyncExitStack()

    async def __aenter__(self) -> Harness:
        from cargamesh_common.crm import LocalMockCRMAdapter, build_crm_adapter
        from cargamesh_common.llm import build_llm_router
        from cargamesh_common.secrets import get_secret_provider
        from cargamesh_common.settings import get_settings
        from orchestrator.runtime import build_runtime, inprocess_gateway

        settings = get_settings()
        tmp = Path(tempfile.mkdtemp(prefix="cargamesh-evals-"))
        key = get_secret_provider().get_or(settings.crm_api_key_secret, "")
        if self.transport == "inprocess":
            from crm_api.main import create_app

            app = create_app(f"sqlite:///{tmp / 'crm.db'}")
            await self.stack.enter_async_context(app.router.lifespan_context(app))
            asgi = httpx.ASGITransport(app=app)
            self.crm_http = httpx.AsyncClient(transport=asgi, base_url="http://crm", headers={"Authorization": f"Bearer {key}"})
            crm = LocalMockCRMAdapter("http://crm", key, transport=asgi)
            gateway = inprocess_gateway(crm)
        else:
            self.crm_http = httpx.AsyncClient(base_url=settings.crm_api_url, headers={"Authorization": f"Bearer {key}"})
            crm = build_crm_adapter(settings)
            gateway = None
        router = build_llm_router(settings, profile=self.profile)
        self.rt = build_runtime(settings, gateway=gateway, crm=crm, router=router, store_url=f"sqlite:///{tmp / 'runs.db'}")
        self.crm = crm
        cards = {c["tenant_id"]: c for c in json.loads((settings.seed_dir / "rate_cards.json").read_text())}
        assert cards["ruta-azul"]["rate_per_lb"] == 2.25, "golden oracle assumes the seeded rate cards"
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.rt.gateway.aclose()
        await self.crm_http.aclose()
        await self.crm.aclose()
        await self.stack.aclose()

    async def stage(self, case: dict[str, Any]) -> None:
        resp = await self.crm_http.post("/v1/admin/fixtures", json=case["fixtures"], headers={"X-Tenant-ID": case["tenant_id"]})
        resp.raise_for_status()


# --------------------------------------------------------------------------- scoring
def _close(a: Any, b: Any, tol: float = 0.011) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) <= tol


def actual_view(row: Any) -> dict[str, Any]:
    st = row.state or {}
    return {
        "status": row.status, "outcome": row.outcome, "hold_reason": (st.get("hold") or {}).get("reason"),
        "review_reasons": sorted(st.get("review_reasons") or []), "categories": sorted({i["category"] for i in st.get("items", [])}),
        "carrier": st.get("carrier"), "customs_value_usd": st.get("customs_value_usd"),
        "de_minimis": (st.get("duties") or {}).get("de_minimis_applied"),
        "duties_usd": (st.get("duties") or {}).get("total_duties_usd"),
        "billing_total_usd": (st.get("billing") or {}).get("total_usd"),
        "billable_lb": (st.get("billing") or {}).get("billable_lb"),
    }


def score(expect: dict[str, Any], actual: dict[str, Any], phase: str) -> list[dict[str, Any]]:
    checks = []
    for key, exp in expect.items():
        if key in ("after_decision",):
            continue
        got = actual.get(key)
        if key in ("review_reasons", "categories"):
            ok = sorted(exp) == sorted(got or [])
        elif key in MONEY or key == "billable_lb":
            ok = _close(exp, got)
        else:
            ok = exp == got
        checks.append({"check": key if phase == "initial" else f"after.{key}", "expected": exp, "actual": got, "ok": ok})
    return checks


async def run_case(h: Harness, case: dict[str, Any]) -> dict[str, Any]:
    from cargamesh_common.domain import ApprovalDecision

    t0 = time.perf_counter()
    await h.stage(case)
    eng = h.rt.engine
    run_id = await eng.submit({**case["scan"], "tenant_id": case["tenant_id"]})
    error = None
    try:
        await eng.execute(run_id)
    except Exception as exc:  # failures are scored, not fatal
        error = f"{type(exc).__name__}: {exc}"
    row = await h.rt.store.get_run(run_id)
    exp = case["expect"]
    initial = actual_view(row)
    # money expectations for HITL cases are checked after approval (the bill is only final then)
    initial_exp = {k: v for k, v in exp.items() if not (exp.get("after_decision") and k in (*MONEY, "billable_lb", "de_minimis"))}
    checks = score(initial_exp, initial, "initial")
    after = None
    if row.status == "awaiting_approval" and case.get("decision"):
        appr = await h.rt.store.pending_approval_for_run(run_id)
        await eng.decide(appr.id, ApprovalDecision(**case["decision"]))
        try:
            await eng.execute(run_id)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        row = await h.rt.store.get_run(run_id)
        after = actual_view(row)
        after_exp = dict(exp.get("after_decision") or {})
        for k in (*MONEY, "billable_lb", "de_minimis"):
            if k in exp and k not in after_exp:
                after_exp[k] = exp[k]
        checks += score(after_exp, after, "after")
    elif exp.get("after_decision"):
        checks.append({"check": "after.reached_review", "expected": True, "actual": False, "ok": False})
    final = after or initial
    if final["status"] == "completed" and (final["outcome"] or "").startswith("billed"):
        pkg = await h.crm.get_package_by_tracking(case["tenant_id"], case["scan"]["tracking"])
        checks.append({"check": "crm.ready_for_dispatch", "expected": "ready_for_dispatch",
                       "actual": pkg.status if pkg else None, "ok": bool(pkg and pkg.status == "ready_for_dispatch"
                                                                         and pkg.billing_invoice_id)})
    llm_calls = [c for s in row.steps or [] for c in s.get("llm_calls", [])]
    return {
        "id": case["id"], "title": case["title"], "tags": case["tags"], "run_id": run_id,
        "passed": all(c["ok"] for c in checks) and error is None, "error": error,
        "failures": [c for c in checks if not c["ok"]], "checks": len(checks),
        "expected_review": exp.get("status") == "awaiting_approval", "predicted_review": initial["status"] == "awaiting_approval",
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1), "llm_cost_usd": round(row.llm_cost_usd, 6),
        "llm_calls": len(llm_calls), "llm_fallbacks": sum(1 for c in llm_calls if c["fallback"]),
        "llm_providers": sorted({c["provider"] for c in llm_calls}), "tool_calls": row.tool_calls,
        "actual": initial, "after_decision": after, "check_results": checks,
    }


def summarize(results: list[dict[str, Any]], profile: str, transport: str, wall_s: float) -> dict[str, Any]:
    from cargamesh_common.rules import load_tariff_rules

    by_check: dict[str, list[bool]] = defaultdict(list)
    by_tag: dict[str, list[bool]] = defaultdict(list)
    for r in results:
        for c in r["check_results"]:
            by_check[c["check"].split(".")[-1] if c["check"].startswith("after.") else c["check"]].append(c["ok"])
        for t in r["tags"]:
            by_tag[t].append(r["passed"])
    tp = sum(r["expected_review"] and r["predicted_review"] for r in results)
    fp = sum((not r["expected_review"]) and r["predicted_review"] for r in results)
    fn = sum(r["expected_review"] and not r["predicted_review"] for r in results)
    prec = tp / (tp + fp) if tp + fp else 1.0
    rec = tp / (tp + fn) if tp + fn else 1.0
    lat = sorted(r["duration_ms"] for r in results)
    llm_calls = sum(r["llm_calls"] for r in results)
    passed = sum(r["passed"] for r in results)
    return {
        "report_id": uuid.uuid4().hex[:10], "created_at": datetime.now(UTC).isoformat(), "profile": profile,
        "transport": transport, "rules_version": load_tariff_rules().version,
        "summary": {
            "cases": len(results), "passed": passed, "pass_rate": round(passed / len(results), 4) if results else 0,
            "hitl_precision": round(prec, 4), "hitl_recall": round(rec, 4),
            "hitl_f1": round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0,
            "straight_through_rate": round(sum(r["actual"]["status"] == "completed" for r in results) / len(results), 4),
            "latency_p50_ms": round(statistics.median(lat), 1) if lat else 0,
            "latency_p95_ms": round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 1) if lat else 0,
            "wall_clock_s": round(wall_s, 2), "llm_calls": llm_calls,
            "llm_fallback_rate": round(sum(r["llm_fallbacks"] for r in results) / llm_calls, 4) if llm_calls else 0,
            "llm_cost_usd": round(sum(r["llm_cost_usd"] for r in results), 6),
            "tool_calls": sum(r["tool_calls"] for r in results),
        },
        "checks": {k: {"passed": sum(v), "total": len(v), "accuracy": round(sum(v) / len(v), 4)} for k, v in sorted(by_check.items())},
        "by_tag": {k: {"passed": sum(v), "total": len(v), "pass_rate": round(sum(v) / len(v), 4)} for k, v in sorted(by_tag.items())},
        "cases": results,
    }


def markdown(rep: dict[str, Any]) -> str:
    s = rep["summary"]
    out = [f"# CargaMesh eval — profile `{rep['profile']}` ({rep['transport']})", "",
           f"Rules `{rep['rules_version']}` · {rep['created_at']}", "",
           "| metric | value |", "|---|---|"]
    out += [f"| {k} | {v} |" for k, v in s.items()]
    out += ["", "## Checks", "", "| check | passed | accuracy |", "|---|---|---|"]
    out += [f"| {k} | {v['passed']}/{v['total']} | {v['accuracy']:.1%} |" for k, v in rep["checks"].items()]
    out += ["", "## Cases", "", "| case | title | result | ms | llm |", "|---|---|---|---|---|"]
    for r in rep["cases"]:
        res = "✅" if r["passed"] else "❌ " + "; ".join(f"{f['check']}: exp {f['expected']} got {f['actual']}" for f in r["failures"])[:160]
        out.append(f"| {r['id']} | {r['title']} | {res} | {r['duration_ms']} | {','.join(r['llm_providers'])} |")
    return "\n".join(out) + "\n"


async def run_eval(profile: str, transport: str, only: set[str] | None = None, write: bool = True,
                   latest: bool = True) -> dict[str, Any]:
    cases = load_cases(only=only)
    nonce = int(time.time()) % 10_000
    t0 = time.perf_counter()
    async with Harness(profile, transport) as h:
        results = []
        for c in cases:
            r = await run_case(h, personalize(c, nonce))
            print(f"  {'PASS' if r['passed'] else 'FAIL'} {r['id']} {r['title'][:60]:<60} {r['duration_ms']:>8.1f} ms"
                  + ("" if r["passed"] else "  " + "; ".join(f"{f['check']}={f['actual']!r} (exp {f['expected']!r})" for f in r["failures"])[:200]
                     + (f" ERR {r['error']}" if r["error"] else "")), flush=True)
            results.append(r)
    rep = summarize(results, profile, transport, time.perf_counter() - t0)
    if write:
        REPORTS.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        (REPORTS / f"{stamp}_{profile}.json").write_text(json.dumps(rep, indent=1, default=str))
        if not only and latest:
            (REPORTS / "latest.json").write_text(json.dumps(rep, indent=1, default=str))
            (REPORTS / "latest.md").write_text(markdown(rep))
    return rep


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default=os.environ.get("LLM_PROFILE", "local-rules"))
    ap.add_argument("--transport", choices=["inprocess", "http"], default="inprocess")
    ap.add_argument("--only", help="comma-separated case ids, e.g. GC41,GC43")
    ap.add_argument("--compare", help="comma-separated profiles to benchmark side by side")
    ap.add_argument("--min-pass-rate", type=float, default=0.0)
    args = ap.parse_args()
    only = set(args.only.split(",")) if args.only else None
    import logging

    logging.disable(logging.WARNING)
    profiles = args.compare.split(",") if args.compare else [args.profile]
    reports = []
    for i, p in enumerate(profiles):
        print(f"\n▶ profile={p} transport={args.transport}")
        reports.append(asyncio.run(run_eval(p, args.transport, only, latest=i == 0)))
    if len(reports) > 1 and not only:
        REPORTS.mkdir(parents=True, exist_ok=True)
        (REPORTS / "benchmark.json").write_text(json.dumps({
            "created_at": datetime.now(UTC).isoformat(), "transport": args.transport,
            "profiles": [{"profile": r["profile"], "report_id": r["report_id"], "summary": r["summary"],
                          "failed_cases": [c["id"] for c in r["cases"] if not c["passed"]]} for r in reports]}, indent=1))
    print()
    keys = ["pass_rate", "hitl_precision", "hitl_recall", "straight_through_rate", "latency_p50_ms", "latency_p95_ms",
            "llm_calls", "llm_fallback_rate", "llm_cost_usd"]
    print(f"{'metric':<24}" + "".join(f"{r['profile']:>22}" for r in reports))
    for k in keys:
        print(f"{k:<24}" + "".join(f"{r['summary'][k]!s:>22}" for r in reports))
    worst = min(r["summary"]["pass_rate"] for r in reports)
    if worst < args.min_pass_rate:
        print(f"\npass rate {worst:.1%} below --min-pass-rate {args.min_pass_rate:.1%}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
