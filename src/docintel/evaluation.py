"""Automated evaluation against ground truth (synthetic or your own labelled set).

    uv run docintel eval --data data/synthetic --provider ollama

Dataset format: a directory with ``manifest.json`` (see synth/generator.py). Each
document entry has ``file``, ``truth`` {document_type, fields, line_items} and
``must_review`` (true for documents that are defective by construction).

Metrics, most important first:
  unsafe_auto_approvals    auto-approved documents with ANY wrong field. Must be 0.
  must_review_recall       share of defective documents routed to needs_review. Must be 1.0.
  field_accuracy           correct fields / all fields (a correct "absent" counts too)
  straight_through_rate    auto-approved share of the non-defective documents
  calibration              accuracy of found fields per confidence bucket
plus line-item accuracy, escalation rate, latency percentiles and cost.

``--gate`` exits non-zero unless the two safety metrics hold and field accuracy is
at least ``--min-field-accuracy``. CI runs it with the rules provider.
"""

from __future__ import annotations

import json
import statistics
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from docintel.config import Settings
from docintel.errors import DocIntelError
from docintel.extract.normalize import norm_text
from docintel.fields import FIELD_SPECS, SPEC_BY_NAME, FieldKind
from docintel.models import ExtractionResult
from docintel.pipeline import Pipeline


def _dec(v) -> Decimal | None:
    try:
        return Decimal(str(v)) if v is not None else None
    except InvalidOperation:
        return None


def fold_accents(text: str) -> str:
    """PEÑA -> PENA. The English Tesseract data cannot print Ñ, so names are compared without accents; how many
    differed only in that is reported as ``accent_only_differences``. The Spanish data (spa) reads them."""
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def field_correct(name: str, predicted: str | None, truth: str | None) -> bool:
    if truth is None or predicted is None:
        return truth is None and predicted is None
    kind = SPEC_BY_NAME[name].kind
    if kind is FieldKind.TEXT:
        return fold_accents(norm_text(predicted)) == fold_accents(norm_text(truth))
    if kind in (FieldKind.MONEY, FieldKind.PERCENT):
        a, b = _dec(predicted), _dec(truth)
        return a is not None and b is not None and abs(a) == abs(b)
    return predicted == truth


def items_correct(result: ExtractionResult, truth_items: list[dict]) -> bool:
    if len(result.line_items) != len(truth_items):
        return False
    pred = sorted((_dec(i.amount) or Decimal(-1)) for i in result.line_items)
    gold = sorted((_dec(i["amount"]) or Decimal(-1)) for i in truth_items)
    return pred == gold


@dataclass
class DocOutcome:
    id: str
    kind: str
    must_review: bool
    decision: str
    confidence: float
    field_results: dict[str, bool] = field(default_factory=dict)
    items_ok: bool | None = None
    type_ok: bool = True
    escalated: bool = False
    latency_s: float = 0.0
    cost_usd: float = 0.0
    reasons: list[str] = field(default_factory=list)
    accent_only: int = 0
    error: str | None = None
    found_confidences: list[tuple[float, bool]] = field(default_factory=list)

    @property
    def all_correct(self) -> bool:
        return self.type_ok and all(self.field_results.values()) and self.items_ok is not False


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    k = min(len(values) - 1, max(0, round(p * (len(values) - 1))))
    return round(values[k], 2)


def evaluate(
    data_dir: str | Path,
    settings: Settings,
    *,
    ids: list[str] | None = None,
    limit: int | None = None,
    workers: int = 1,
    progress: Callable[[str], None] | None = None,
) -> dict:
    data_dir = Path(data_dir)
    manifest = json.loads((data_dir / "manifest.json").read_text())
    docs = [d for d in manifest["documents"] if not ids or d["id"] in ids][: limit or None]
    pipeline = Pipeline(settings)

    def run(job: tuple[int, dict]) -> DocOutcome:
        n, entry = job
        out, line = _evaluate_one(pipeline, data_dir, entry)
        if progress:
            progress(f"[{n}/{len(docs)}] {line}")
        return out

    with ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="eval") as pool:
        outcomes = list(pool.map(run, enumerate(docs, start=1)))
    return build_report(outcomes, settings, data_dir)


def _evaluate_one(pipeline: Pipeline, data_dir: Path, entry: dict) -> tuple[DocOutcome, str]:
    """Process one document and compare it with its ground truth. Returns the outcome and a progress line."""
    truth = entry["truth"]
    try:
        result = pipeline.process((data_dir / entry["file"]).read_bytes(), entry["file"])
    except DocIntelError as exc:
        failed = DocOutcome(entry["id"], entry["kind"], entry["must_review"], "error", 0.0, error=exc.message)
        return failed, f"{entry['id']}: ERROR {exc.message}"
    out = DocOutcome(
        id=entry["id"],
        kind=entry["kind"],
        must_review=entry["must_review"],
        decision=result.decision.status,
        confidence=result.decision.confidence,
        type_ok=(result.document_type == truth["document_type"])
        or {result.document_type, truth["document_type"]} <= {"invoice", "receipt"},
        escalated=any(a.tier == "strong" for a in result.attempts),
        latency_s=result.timings_s.get("total_s", 0.0),
        cost_usd=result.total_cost_usd,
        reasons=sorted({r.code for r in result.decision.reasons if r.severity == "hard"}),
    )
    if truth["fields"]:  # documents with field truth (not the memo)
        values = result.values()
        for spec in FIELD_SPECS:
            ok = field_correct(spec.name, values.get(spec.name), truth["fields"].get(spec.name))
            out.field_results[spec.name] = ok
            if ok and spec.kind is FieldKind.TEXT:
                out.accent_only += norm_text(values.get(spec.name)) != norm_text(truth["fields"].get(spec.name))
            f = result.fields[spec.name]
            if f.found:
                out.found_confidences.append((f.confidence, ok))
        out.items_ok = items_correct(result, truth["line_items"])
    wrong = [k for k, ok in out.field_results.items() if not ok]
    line = (
        f"{entry['id']:30s} {out.decision:13s} conf={out.confidence:.2f} "
        f"{'ESC ' if out.escalated else ''}{out.latency_s:5.1f}s"
        + (f" wrong={wrong}" if wrong else "")
        + ("" if out.items_ok in (True, None) else " items=WRONG")
        + (f" hard={out.reasons}" if out.reasons else "")
    )
    return out, line


def build_report(outcomes: list[DocOutcome], settings: Settings, data_dir: Path) -> dict:
    scored = [o for o in outcomes if o.field_results]
    field_total = sum(len(o.field_results) for o in scored)
    field_ok = sum(sum(o.field_results.values()) for o in scored)
    per_field = {
        spec.name: round(sum(o.field_results[spec.name] for o in scored) / len(scored), 3) if scored else None
        for spec in FIELD_SPECS
    }
    approved = [o for o in outcomes if o.decision == "auto_approved"]
    unsafe = [o.id for o in approved if not o.all_correct or o.must_review]
    must = [o for o in outcomes if o.must_review]
    normal = [o for o in outcomes if not o.must_review]
    buckets = {"0.00-0.50": [], "0.50-0.85": [], "0.85-0.95": [], "0.95-1.00": []}
    for o in scored:
        for conf, ok in o.found_confidences:
            key = (
                "0.00-0.50"
                if conf < 0.5
                else "0.50-0.85"
                if conf < 0.85
                else "0.85-0.95"
                if conf < 0.95
                else "0.95-1.00"
            )
            buckets[key].append(ok)
    latencies = [o.latency_s for o in outcomes if o.decision != "error"]

    def kind_stats(kind: str) -> dict:
        group = [o for o in scored if o.kind == kind]
        tot = sum(len(o.field_results) for o in group)
        return {
            "documents": len([o for o in outcomes if o.kind == kind]),
            "field_accuracy": round(sum(sum(o.field_results.values()) for o in group) / tot, 3) if tot else None,
            "auto_approved": sum(o.decision == "auto_approved" for o in outcomes if o.kind == kind),
        }

    metrics = {
        "documents": len(outcomes),
        "errors": sum(o.decision == "error" for o in outcomes),
        "unsafe_auto_approvals": len(unsafe),
        "auto_approved_precision": round(1 - len(unsafe) / len(approved), 3) if approved else None,
        "must_review_recall": round(sum(o.decision == "needs_review" for o in must) / len(must), 3) if must else None,
        "field_accuracy": round(field_ok / field_total, 4) if field_total else None,
        "accent_only_differences": sum(o.accent_only for o in outcomes),
        "document_exact_rate": round(sum(o.all_correct for o in scored) / len(scored), 3) if scored else None,
        "line_item_accuracy": round(sum(bool(o.items_ok) for o in scored) / len(scored), 3) if scored else None,
        "straight_through_rate": round(sum(o.decision == "auto_approved" for o in normal) / len(normal), 3)
        if normal
        else None,
        "escalation_rate": round(sum(o.escalated for o in outcomes) / len(outcomes), 3) if outcomes else None,
        "latency_s": {
            "mean": round(statistics.mean(latencies), 2) if latencies else 0.0,
            "p50": _pct(latencies, 0.5),
            "p95": _pct(latencies, 0.95),
        },
        "total_cost_usd": round(sum(o.cost_usd for o in outcomes), 6),
    }
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": str(data_dir),
        "provider": settings.llm_provider,
        "auto_approve_threshold": settings.auto_approve_threshold,
        "metrics": metrics,
        "per_field_accuracy": per_field,
        "by_kind": {k: kind_stats(k) for k in ("digital", "scanned", "photo") if any(o.kind == k for o in outcomes)},
        "calibration": {
            k: {"n": len(v), "accuracy": round(sum(v) / len(v), 3) if v else None} for k, v in buckets.items()
        },
        "unsafe_documents": unsafe,
        "documents": [o.__dict__ | {"all_correct": o.all_correct} for o in outcomes],
    }


def gate(report: dict, min_field_accuracy: float) -> list[str]:
    m = report["metrics"]
    failures = []
    if m["unsafe_auto_approvals"]:
        failures.append(
            f"{m['unsafe_auto_approvals']} wrong document(s) were auto-approved: {report['unsafe_documents']}"
        )
    if m["must_review_recall"] is not None and m["must_review_recall"] < 1.0:
        failures.append(f"must_review_recall {m['must_review_recall']} < 1.0")
    if m["errors"]:
        failures.append(f"{m['errors']} document(s) errored")
    if m["field_accuracy"] is not None and m["field_accuracy"] < min_field_accuracy:
        failures.append(f"field_accuracy {m['field_accuracy']} < {min_field_accuracy}")
    return failures


def render_markdown(report: dict) -> str:
    m = report["metrics"]
    lines = [
        f"# docintel evaluation: {report['provider']}",
        "",
        f"Generated {report['generated_at']} on `{report['dataset']}` "
        f"(auto-approve threshold {report['auto_approve_threshold']}).",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Documents | {m['documents']} (errors: {m['errors']}) |",
        f"| **Unsafe auto-approvals** (must be 0) | **{m['unsafe_auto_approvals']}** |",
        f"| **Must-review recall** (must be 1.0) | **{m['must_review_recall']}** |",
        f"| Auto-approved precision | {m['auto_approved_precision']} |",
        f"| Field accuracy | {m['field_accuracy']} |",
        f"| Accent-only differences (counted as correct) | {m['accent_only_differences']} |",
        f"| Document exact rate | {m['document_exact_rate']} |",
        f"| Line-item accuracy | {m['line_item_accuracy']} |",
        f"| Straight-through rate | {m['straight_through_rate']} |",
        f"| Escalation rate | {m['escalation_rate']} |",
        "| Latency mean / p50 / p95 (s) | {mean} / {p50} / {p95} |".format(**m["latency_s"]),
        f"| Total cost (USD) | {m['total_cost_usd']} |",
        "",
        "## Per-field accuracy",
        "",
        "| Field | Accuracy |",
        "|---|---|",
        *[f"| {k} | {v} |" for k, v in report["per_field_accuracy"].items()],
        "",
        "## By document kind",
        "",
        "| Kind | Documents | Field accuracy | Auto-approved |",
        "|---|---|---|---|",
        *[
            f"| {k} | {v['documents']} | {v['field_accuracy']} | {v['auto_approved']} |"
            for k, v in report["by_kind"].items()
        ],
        "",
        "## Calibration (found fields)",
        "",
        "| Confidence | Fields | Accuracy |",
        "|---|---|---|",
        *[f"| {k} | {v['n']} | {v['accuracy']} |" for k, v in report["calibration"].items()],
        "",
        "## Documents",
        "",
        "| Document | Kind | Decision | Confidence | All correct | Escalated | Hard reasons |",
        "|---|---|---|---|---|---|---|",
        *[
            f"| {d['id']} | {d['kind']} | {d['decision']} | {d['confidence']:.2f} | "
            f"{'yes' if d['all_correct'] else 'NO'} | {'yes' if d['escalated'] else ''} | {', '.join(d['reasons'])} |"
            for d in report["documents"]
        ],
    ]
    return "\n".join(lines) + "\n"
