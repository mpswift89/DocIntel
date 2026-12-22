"""Run every lab from labs.yaml in a temporary copy of the repo and check its hypothesis.

Your working tree is never modified, except EXPERIMENTS.md when you pass --write.

Usage:
    python labs/check.py              # all labs; also checks the line numbers and results in EXPERIMENTS.md
    python labs/check.py --lab 4      # one lab
    python labs/check.py --write      # refresh line numbers and measured results in EXPERIMENTS.md
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "EXPERIMENTS.md"
Change = Literal["up", "down", "same"]
Metrics = dict[str, float]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Edit(Strict):
    file: str
    find: str
    replace: str


class Variant(Strict):
    name: str
    edits: list[Edit]
    expect: dict[str, Change]
    advance_db: bool = False
    run: Literal["eval", "dataset", "boundary"] | None = None


class Lab(Strict):
    id: int
    title: str
    run: Literal["eval", "dataset", "boundary"] = "eval"
    setup: list[Edit] = []
    variants: list[Variant]


class LabError(RuntimeError):
    pass


DATASET_SCRIPT = """
import json
from app.finetuning.dataset_builder import build_all, validate
s = build_all()["sft"]
r = validate("sft", s["train"], s["val"])
print(json.dumps({"leaked_rows": r.leaked_rows, "neighbour_baseline": r.neighbour_baseline}))
"""
BOUNDARY_SCRIPT = """
import json
from app.config import load_settings
from app.observability import configure_logging
from app.finetuning.compare_baseline import compare_boundaries
configure_logging("ERROR")
rows = [r for r in compare_boundaries(load_settings()).freshness if r.task == "policy_change"]
print(json.dumps({r.approach + "_after_change": float(r.after_change) for r in rows}))
"""


def load_labs() -> list[Lab]:
    return [
        Lab.model_validate(item)
        for item in yaml.safe_load((ROOT / "labs/labs.yaml").read_text(encoding="utf-8"))
    ]


def copy_repo(target: Path) -> None:
    skip = shutil.ignore_patterns("__pycache__")
    shutil.copytree(ROOT / "app", target / "app", ignore=skip)
    shutil.copytree(ROOT / "configs", target / "configs")
    shutil.copytree(ROOT / "data/docs", target / "data/docs")


def apply(edits: list[Edit], root: Path) -> None:
    for edit in edits:
        path = root / edit.file
        text = path.read_text(encoding="utf-8")
        if text.count(edit.find) != 1:
            raise LabError(
                f"{edit.file}: expected this text exactly once, found {text.count(edit.find)}x: {edit.find.strip()!r}. "
                "Is a lab edit still applied? See `git diff`."
            )
        path.write_text(text.replace(edit.find, edit.replace), encoding="utf-8")


def python(root: Path, *args: str) -> str:
    # The labs are defined for the offline mock, whatever is in your .env.
    env = {**os.environ, "LLM_PROVIDER": "mock", "LLM_MODEL": "", "EMBEDDING_BACKEND": "hash", "LAB_CONFIG": "",
           "LLM_CONTEXT_WINDOW": "", "LLM_BASE_URL": "", "QDRANT_URL": "", "PYTHONPATH": "", "PYTHONDONTWRITEBYTECODE": "1"}  # fmt: skip
    done = subprocess.run(
        [sys.executable, *args], cwd=root, env=env, capture_output=True, text=True, timeout=120
    )
    if done.returncode:
        raise LabError(f"`python {' '.join(args)[:80]}` failed:\n{(done.stderr or done.stdout)[-1500:]}")
    return done.stdout


def measure(kind: str, edits: list[Edit], advance_db: bool = False) -> Metrics:
    with tempfile.TemporaryDirectory(prefix="lab-") as folder:
        root = Path(folder)
        copy_repo(root)
        apply(edits, root)
        if kind == "dataset":
            return json.loads(python(root, "-c", DATASET_SCRIPT))  # type: ignore[no-any-return]
        if kind == "boundary":
            return json.loads(python(root, "-c", BOUNDARY_SCRIPT))  # type: ignore[no-any-return]
        python(root, "-m", "app.tools.seed_db")
        python(root, "-m", "app.rag.ingest")
        if advance_db:
            python(root, "-m", "app.tools.seed_db", "--advance")
        python(root, "-m", "app.eval.runner", "--json-out", "report.json")
        report: dict[str, Any] = json.loads((root / "report.json").read_text(encoding="utf-8"))
        metrics: Metrics = {k: v for k, v in report["metrics"].items() if v is not None}
        for name, row in report["by_category"].items():
            metrics[f"pass:{name}"] = row["passed"]
            metrics[f"facts:{name}"] = row["fact_accuracy"]
            if row["evidence_mrr"] is not None:
                metrics[f"mrr:{name}"] = row["evidence_mrr"]
        return metrics


class Outcome(BaseModel):
    lab: int
    variant: str
    rows: list[
        tuple[str, float, float, Change, bool]
    ]  # metric, before, after, expected change, hypothesis holds


def run_variant(lab: Lab, variant: Variant) -> Outcome:
    kind = variant.run or lab.run
    before = measure(kind, lab.setup, variant.advance_db)
    after = measure(kind, lab.setup + variant.edits, variant.advance_db)
    rows: list[tuple[str, float, float, Change, bool]] = []
    for name, expected in variant.expect.items():
        a, b = before[name], after[name]
        actual = "same" if abs(a - b) < 1e-9 else ("up" if b > a else "down")
        rows.append((name, a, b, expected, actual == expected))
    return Outcome(lab=lab.id, variant=variant.name, rows=rows)


# --- keeping EXPERIMENTS.md honest -------------------------------------------------------------------------------


def number(value: float) -> str:
    return f"{value:.0f}" if value == int(value) or value >= 100 else f"{value:.3f}".rstrip("0")


def results_table(outcomes: list[Outcome]) -> str:
    lines = ["| Change | Metric | Before | After |", "|---|---|---|---|"]
    for outcome in outcomes:
        lines += [
            f"| {outcome.variant} | `{name}` | {number(a)} | {number(b)} |"
            for name, a, b, _, _ in outcome.rows
        ]
    return "\n".join(lines)


def line_of(edit: Edit) -> int:
    text = (ROOT / edit.file).read_text(encoding="utf-8")
    return text[: text.index(edit.find)].count("\n") + 1


def refresh(guide: str, labs: list[Lab], outcomes: list[Outcome]) -> str:
    """Rewrite `file:line` references and the measured table inside each lab's section."""
    sections = re.split(r"(?m)^(?=## Lab \d+)", guide)
    for i, section in enumerate(sections):
        match = re.match(r"## Lab (\d+)", section)
        if not match:
            continue
        lab = next(item for item in labs if item.id == int(match[1]))
        for edit in lab.setup + [e for v in lab.variants for e in v.edits]:
            try:
                line = line_of(edit)
            except ValueError:
                continue  # the text only exists after the setup edit
            # The guide marks each reference with the text on that line: [`file:12`](file#L12) `text`
            anchor = edit.find.strip().splitlines()[0].strip()
            pattern = (
                rf"\[`{re.escape(edit.file)}:\d+`\]\({re.escape(edit.file)}#L\d+\)(?= `{re.escape(anchor)}`)"
            )
            section, count = re.subn(pattern, f"[`{edit.file}:{line}`]({edit.file}#L{line})", section)
            if not count:
                raise LabError(f"EXPERIMENTS.md, lab {lab.id}: no reference to {edit.file} `{anchor}`")
        table = results_table([o for o in outcomes if o.lab == lab.id])
        section, count = re.subn(
            r"(<!-- measured -->\n)(?:.*?\n)?(<!-- /measured -->)",
            lambda m, table=table: f"{m[1]}{table}\n{m[2]}",
            section,
            flags=re.DOTALL,
        )
        if count != 1:
            raise LabError(f"EXPERIMENTS.md, lab {lab.id}: expected one measured block, found {count}")
        sections[i] = section
    return "".join(sections)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--lab", type=int, help="run only this lab")
    parser.add_argument(
        "--write", action="store_true", help="refresh line numbers and results in EXPERIMENTS.md"
    )
    args = parser.parse_args()
    labs = load_labs()
    chosen = [lab for lab in labs if args.lab in (None, lab.id)]
    if not chosen:
        sys.exit(f"there is no lab {args.lab}")
    jobs = [(lab, variant) for lab in chosen for variant in lab.variants]
    failed = False
    outcomes: list[Outcome] = []
    with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 2)) as pool:
        futures = [pool.submit(run_variant, lab, variant) for lab, variant in jobs]
        for (lab, variant), future in zip(jobs, futures, strict=True):
            print(f"\nLab {lab.id}: {lab.title} [{variant.name}]")
            try:
                outcome = future.result()
            except LabError as exc:
                failed = True
                print(f"  ERROR {exc}")
                continue
            outcomes.append(outcome)
            for name, a, b, expected, ok in outcome.rows:
                failed = failed or not ok
                print(
                    f"  {'ok  ' if ok else 'FAIL'} {name:<24}{number(a):>9} -> {number(b):<9} expected: {expected}"
                )
    if args.lab is None and not failed:
        current = GUIDE.read_text(encoding="utf-8")
        try:
            updated = refresh(current, labs, outcomes)
        except LabError as exc:
            sys.exit(f"\n{exc}")
        if args.write:
            GUIDE.write_text(updated, encoding="utf-8")
            print("\nEXPERIMENTS.md is up to date.")
        elif updated != current:
            failed = True
            print("\nFAIL EXPERIMENTS.md has old line numbers or results. Run `make lab-docs`.")
    print("\nSome labs do not behave as described." if failed else "\nAll labs behave as described.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
