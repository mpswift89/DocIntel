"""Command line: extract | serve | key | purge | audit | synth | eval | doctor.

    uv run docintel doctor
    uv run docintel synth --out data/synthetic
    uv run docintel extract data/synthetic/scan_classic_skew4.pdf
    uv run docintel eval --data data/synthetic --gate
    uv run docintel serve --port 8000

``--provider`` on any command overrides DOCINTEL_LLM_PROVIDER for that run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _settings(provider: str | None):
    from docintel.config import Settings

    return Settings(llm_provider=provider) if provider else Settings()


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


def cmd_extract(args: argparse.Namespace) -> int:
    from docintel.errors import DocIntelError
    from docintel.pipeline import Pipeline

    settings = _settings(args.provider)
    path = Path(args.file)
    try:
        result = Pipeline(settings).process(path.read_bytes(), path.name)
    except DocIntelError as exc:
        _err(f"error [{exc.code}]: {exc.message}" + (f"\nhint: {exc.hint}" if exc.hint else ""))
        return 2
    payload = result.model_dump_json(indent=2)
    if args.out:
        Path(args.out).write_text(payload)
    if args.json:
        print(payload)
        return 0
    d = result.decision
    pages = ", ".join(f"p{p.number}:{p.route}" for p in result.pages)
    print(f"{path.name}  [{result.document_type}, {pages}]")
    verdict = "AUTO-APPROVED" if d.status == "auto_approved" else "NEEDS REVIEW"
    print(f"  -> {verdict}  (confidence {d.confidence:.2f}, threshold {d.threshold})\n")
    for name, f in result.fields.items():
        if not f.found:
            print(f"  {name:15s} -")
            continue
        cite = ",".join(f.citation.line_ids) if f.citation else "?"
        print(f"  {name:15s} {f.value!s:32s} {f.grounding.value:10s} {f.confidence:.2f}  [{cite}]")
    if result.line_items:
        print(f"\n  line items: {len(result.line_items)}")
        for it in result.line_items[:8]:
            print(
                f"    {it.index:>2}. {it.description[:38]:38s} "
                f"{it.quantity or '':>6} x {it.unit_price or '':>9} = {it.amount}"
                + (f"  (tax {it.tax})" if it.tax else "")
            )
        if len(result.line_items) > 8:
            print(f"    ... {len(result.line_items) - 8} more")
    print("\n  checks:")
    for c in result.math_checks:
        print(f"    {c.status.upper():7s} {c.name}: {c.message}")
    if d.reasons:
        print("\n  reasons:")
        for r in d.reasons:
            print(f"    [{r.severity}] {r.code}: {r.message}")
    print("\n  attempts:")
    for a in result.attempts:
        extra = f" error={a.error}" if a.error else f" {a.status} conf={a.confidence:.2f}"
        print(f"    {a.tier:6s} {a.provider}/{a.model} {a.latency_s:.1f}s tokens={a.input_tokens}/{a.output_tokens}"
              f" cost=${a.cost_usd:.5f}{extra}")  # fmt: skip
    print(f"\n  timings: {result.timings_s}")
    if args.out:
        print(f"  full JSON written to {args.out}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from docintel.api.app import create_app
    from docintel.api.auth import is_loopback

    settings = _settings(args.provider)
    if not settings.auth_enabled and not is_loopback(args.host):
        _err(f"refusing to listen on {args.host} without authentication: set DOCINTEL_API_KEYS (see `docintel key`)"
             " or DOCINTEL_OIDC_ISSUER")  # fmt: skip
        return 2
    app = create_app(settings)
    uvicorn.run(app, host=args.host, port=args.port, log_config=None)
    return 0


def cmd_key(args: argparse.Namespace) -> int:
    from docintel.api.auth import new_key

    key, digest = new_key()
    print(f"key (give it to {args.name}; it is not stored anywhere):\n  {key}\n")
    print("add to DOCINTEL_API_KEYS on the server:")
    print("  " + json.dumps({"name": args.name, "role": args.role, "sha256": digest}))
    return 0


def _store(provider: str | None):
    from docintel.api.jobs import JobStore

    settings = _settings(provider)
    return settings, JobStore(settings.data_dir / "jobs.sqlite3")


def cmd_purge(args: argparse.Namespace) -> int:
    settings, store = _store(args.provider)
    days = args.days or settings.retention_days
    if not days:
        _err("give --days, or set DOCINTEL_RETENTION_DAYS")
        return 2
    ids, waiting = store.expired(days)
    if args.dry_run:
        print(f"would erase {len(ids)} document(s) older than {days} days; {waiting} older one(s) wait for review")
        return 0
    print(json.dumps(store.purge(days, "cli")))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    _, store = _store(args.provider)
    if args.csv:
        import csv

        out = csv.writer(sys.stdout)
        out.writerow(["id", "ts", "actor", "action", "job_id", "detail", "hash"])
        after = 0
        while rows := store.audit_entries(after=after, limit=1000):
            for r in rows:
                out.writerow(
                    [r["id"], r["ts"], r["actor"], r["action"], r["job_id"], json.dumps(r["detail"]), r["hash"]]
                )
            after = rows[-1]["id"]
    chain = store.verify_audit()
    _err(json.dumps(chain))
    return 0 if chain["ok"] else 1


def cmd_synth(args: argparse.Namespace) -> int:
    from docintel.synth import DEFAULT_CASES, courier_cases, generate_dataset

    if args.set == "courier" and not 1 <= args.count <= 5000:
        _err("--count must be between 1 and 5000")
        return 2
    args.out = args.out or ("data/courier" if args.set == "courier" else "data/synthetic")
    manifest = generate_dataset(
        args.out, courier_cases(args.count, args.seed) if args.set == "courier" else DEFAULT_CASES
    )
    docs = manifest["documents"]
    scanned = sum(d["kind"] == "scanned" for d in docs)
    photos = sum(d["kind"] == "photo" for d in docs)
    must = sum(d["must_review"] for d in docs)
    print(
        f"wrote {len(docs)} documents to {args.out} "
        f"({len(docs) - scanned - photos} digital, {scanned} scanned, {photos} photos, {must} must-review)"
    )
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from docintel.evaluation import evaluate, gate, render_markdown

    settings = _settings(args.provider)
    if not (Path(args.data) / "manifest.json").exists():
        _err(f"no manifest.json in {args.data}; run `docintel synth --out {args.data}` first")
        return 2
    report = evaluate(args.data, settings, ids=args.ids, limit=args.limit, workers=args.workers, progress=_err)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"eval-{settings.llm_provider}-{report['generated_at'].replace(':', '').replace('+0000', 'Z')}"
    (out / f"{stem}.json").write_text(json.dumps(report, indent=2, default=str))
    (out / f"{stem}.md").write_text(render_markdown(report))
    m = report["metrics"]
    print(json.dumps({k: m[k] for k in m}, indent=2))
    print(f"report: {out / stem}.md")
    if args.gate:
        failures = gate(report, args.min_field_accuracy)
        if failures:
            for f in failures:
                _err(f"GATE FAILED: {f}")
            return 1
        _err("gate passed")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    import platform

    from docintel import PIPELINE_VERSION, __version__
    from docintel.errors import DocIntelError
    from docintel.ingest.ocr import ensure_tesseract
    from docintel.llm import create_provider

    settings = _settings(args.provider)
    ok = True
    print(f"docintel {__version__} (pipeline {PIPELINE_VERSION}) on Python {platform.python_version()}")
    try:
        import pytesseract

        version = ensure_tesseract(settings)
        langs = pytesseract.get_languages(config="")
        has = settings.tesseract_lang in langs
        print(f"[{'ok' if has else '!!'}] tesseract {version}; languages {langs}")
        if "osd" not in langs:
            print("[!!] osd.traineddata missing: orientation falls back to the slower OCR vote")
        ok &= has
    except DocIntelError as exc:
        ok = False
        print(f"[!!] {exc.message} {exc.hint or ''}")
    health = create_provider(settings).health()
    print(f"[{'ok' if health.get('ok') else '!!'}] llm provider: {json.dumps(health)}")
    ok &= bool(health.get("ok"))
    data_dir = settings.data_dir
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / ".write-test"
        probe.write_text("ok")
        probe.unlink()
        print(f"[ok] data dir writable: {data_dir.resolve()}")
    except OSError as exc:
        ok = False
        print(f"[!!] data dir {data_dir}: {exc}")
    print("ready" if ok else "NOT ready")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="docintel", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--provider", choices=["ollama", "anthropic", "rules"], help="override DOCINTEL_LLM_PROVIDER")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("extract", help="extract one document and print the result")
    p.add_argument("file")
    p.add_argument("--json", action="store_true", help="print the full JSON result")
    p.add_argument("--out", help="also write the JSON result to this file")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("serve", help="run the HTTP API")
    p.add_argument("--host", default=os.environ.get("DOCINTEL_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("DOCINTEL_PORT", "8000")))
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("key", help="create a named API key")
    p.add_argument("--name", required=True, help="the system that will use it, e.g. erp")
    p.add_argument("--role", required=True, choices=["uploader", "reviewer", "auditor", "admin"])
    p.set_defaults(func=cmd_key)

    p = sub.add_parser("purge", help="erase documents past their retention period")
    p.add_argument("--days", type=int)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_purge)

    p = sub.add_parser("audit", help="check the audit log, and optionally export it")
    p.add_argument("--csv", action="store_true", help="write every entry to standard output")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("synth", help="generate the synthetic messy test set")
    p.add_argument("--set", choices=["regression", "courier"], default="regression",
                   help="regression: the mixed test set; courier: Dominican courier invoices for the demo")  # fmt: skip
    p.add_argument("--count", type=int, default=100, help="how many courier invoices (default 100)")
    p.add_argument("--seed", type=int, default=9000, help="another number gives other courier invoices")
    p.add_argument("--out", help="default: data/synthetic, or data/courier")
    p.set_defaults(func=cmd_synth)

    p = sub.add_parser("eval", help="run the automated evaluation")
    p.add_argument("--data", default="data/synthetic")
    p.add_argument("--workers", type=int, default=1, help="documents at once (latency is only fair with 1)")
    p.add_argument("--out", default="reports")
    p.add_argument("--ids", nargs="*", help="only these document ids")
    p.add_argument("--limit", type=int)
    p.add_argument("--gate", action="store_true", help="exit 1 unless the safety gates pass")
    p.add_argument("--min-field-accuracy", type=float, default=0.0)
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("doctor", help="check Tesseract, the LLM provider and the data dir")
    p.set_defaults(func=cmd_doctor)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
