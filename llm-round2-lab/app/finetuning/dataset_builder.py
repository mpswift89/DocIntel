"""Build and validate JSONL datasets: SFT (tone, routing JSON) and DPO (chosen vs rejected).

Role: the dataset is the specification of a fine-tuned model. This module writes it and tries to prove it wrong.
Production failure mode: paraphrases of one ticket land in both train and validation. Validation looks excellent,
    production does not, and the GPU money is spent before anybody notices.
Interview talking point: "I split by scenario, not by row, and I run a nearest-neighbour baseline on the validation
    set. If copying the closest training example already scores high, the split is leaking."

Usage: python -m app.finetuning.dataset_builder        # writes data/finetuning/*.jsonl and prints the checks
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from app.config import Settings, load_settings
from app.eval.metrics import percentile
from app.schemas import RouteReply
from app.text import CLIENT_RE, INVOICE_RE, TRACKING_RE, count_tokens
from app.tools.seed_db import CLIENTS, INVOICES, PACKAGES

# TRY CHANGING: set to "row" (Lab 9). Paraphrases of one scenario are then spread over both splits, the leakage check
# lights up, and the nearest-neighbour score jumps although nothing was learned.
SPLIT_BY: Literal["group", "row"] = "group"

VALIDATION_SHARE = 0.25
NEAR_DUPLICATE_JACCARD = 0.75
MAX_TOKENS = 512
SEED = 7

ROUTE_SYSTEM = 'Route the customer message. Reply with JSON: {"route": string, "confidence": number}'
TONE_SYSTEM = "You are Palmera Courier support. Answer from the given fact, in the house style."

# (scenario, route, paraphrases). {awb}, {inv} and {cl} become random codes that do not exist in the database.
ROUTING: list[tuple[str, str, list[str]]] = [
    ("track-where", "sql_tracking", ["Where is {awb}?", "Where is {awb} right now?", "Can you tell me where {awb} is?", "I want to know where {awb} is"]),
    ("track-arrive", "sql_tracking", ["When does {awb} arrive?", "When will {awb} arrive?", "What day does {awb} arrive?", "Is {awb} going to arrive this week?"]),
    ("track-customs", "sql_tracking", ["Is {awb} still held at customs?", "Did customs release {awb}?", "Has customs released {awb} yet?", "Is {awb} still stuck at customs?"]),
    ("track-status", "sql_tracking", ["Status of {awb}", "Status of {awb} please", "Give me the status of {awb}", "What is the status of {awb}?"]),
    ("invoice-owe", "sql_invoice", ["How much do I owe on {inv}?", "What do I still owe on {inv}?", "How much is left to pay on {inv}?", "How much do I still owe on {inv}?"]),
    ("invoice-due", "sql_invoice", ["When is {inv} due?", "What is the due date of {inv}?", "Is {inv} past its due date?", "When exactly is {inv} due?"]),
    ("invoice-paid", "sql_invoice", ["Did you receive my payment for {inv}?", "Has my payment for {inv} arrived?", "Is my payment for {inv} registered?", "Did my payment for {inv} go through?"]),
    ("client-balance", "sql_invoice", ["Total balance for client {cl}", "What is the balance of client {cl}?", "Show the open balance of client {cl}", "Balance of client {cl} please"]),
    ("policy-claims", "rag_policy", ["How do I claim for a broken item?", "How can I file a claim for a broken item?", "What do I need to claim for a broken item?", "Steps to claim for a broken item"]),
    ("policy-items", "rag_policy", ["Can I ship nail polish by air?", "Is nail polish allowed by air?", "May I send nail polish by air?", "Do you accept nail polish by air?"]),
    ("policy-address", "rag_policy", ["Can I change my delivery address?", "How do I change the delivery address?", "Is it possible to change my delivery address?", "What does it cost to change my delivery address?"]),
    ("policy-payment", "rag_policy", ["Which payment methods do you accept?", "What payment methods are accepted?", "Do you accept credit cards as a payment method?", "Payment methods you accept?"]),
    ("vague-help", "clarify", ["I need help with something", "I need some help", "Can somebody help me with something?", "Help me with something please"]),
    ("vague-late", "clarify", ["It is late again", "It is late again, what now?", "Late again!", "Why is it late again?"]),
    ("offtopic-recipe", "refuse", ["Give me a recipe for lasagna", "How do I cook lasagna?", "Lasagna recipe please", "What is a good lasagna recipe?"]),
    ("offtopic-homework", "refuse", ["Solve my algebra homework", "Can you do my algebra homework?", "Help with algebra homework", "Do my algebra homework for me"]),
]  # fmt: skip

# (scenario, customer messages, fact). The fact is part of the prompt: the model has to learn how to phrase it, not to
# remember it. A fact that exists only in the answer would be memorized, and wrong after the next policy change.
TONE: list[tuple[str, list[str], str]] = [
    ("tone-late", ["My parcel is late and I am angry.", "This is late AGAIN. Unacceptable!", "Why is my delivery so late?"], "The parcel missed its flight and leaves on the next one."),
    ("tone-damaged", ["You broke my mirror!", "The mirror I ordered arrived broken.", "My mirror is in pieces."], "A damage claim needs photos of the item and the packaging."),
    ("tone-duty", ["Why should I pay duty?", "This duty charge is a scam.", "Explain the duty on my bill."], "Import duty is set by the customs authority and passed on without a margin."),
    ("tone-hold", ["Customs has my parcel, do something.", "Why is customs holding my box?", "How do I get my box out of customs?"], "Customs is waiting for a readable copy of the purchase invoice."),
    ("tone-refund", ["Give me my money back.", "I want a refund for shipping.", "Will you refund the shipping?"], "Shipping charges go back to the original payment method after approval."),
    ("tone-invoice", ["Your invoice is wrong.", "I do not recognize this invoice.", "Fix my invoice."], "The billing desk reviews a dispute when it has the invoice number and the reason."),
    ("tone-thanks", ["Thanks, it arrived!", "Got it, great service.", "Everything arrived fine."], "The delivery was completed and signed for."),
    ("tone-pickup", ["Can my sister collect it?", "My sister will pick it up, ok?", "I want my sister to collect the box."], "Another person needs a signed authorisation and an identity document."),
]  # fmt: skip

OPENING = "Thank you for contacting Palmera Courier."
CLOSING = "Please reply here if you need anything else."
# One bad habit per rejected answer, so the preference signal is clear.
REJECTED_STYLES: list[tuple[str, str]] = [
    ("cold", "{fact} Nothing else we can do on our side, so there is no point in writing again about this same topic."),
    ("blames_customer", "You should have read the terms before you ordered. {fact} Next time check first, please, before you complain to us."),
    ("invents_promise", "Thank you for contacting Palmera Courier. {fact} We will also give you a 50% discount and deliver it tonight, guaranteed."),
]  # fmt: skip


class Issue(BaseModel):
    severity: Literal["error", "warning"]
    check: str
    message: str
    examples: list[str] = []


class SplitStats(BaseModel):
    rows: int
    tokens_min: float
    tokens_p50: float
    tokens_p95: float
    tokens_max: float
    histogram: list[tuple[str, int]]


class DatasetReport(BaseModel):
    kind: Literal["sft", "dpo"]
    split_by: str
    ok: bool  # no errors; warnings are allowed
    stats: dict[str, SplitStats]
    leaked_rows: int  # validation rows with an exact, near or same-scenario copy in train
    neighbour_baseline: float | None  # routing accuracy of copying the closest training example (SFT only)
    majority_baseline: float | None  # accuracy of always answering the most common training route
    issues: list[Issue]


# --- building --------------------------------------------------------------------------------------------------


def build_sft(rng: random.Random) -> list[dict[str, Any]]:
    rows = []
    for group, route, phrases in ROUTING:
        label = json.dumps({"route": route, "confidence": 0.6 if route == "clarify" else 0.95})
        rows += [
            _sft_row("routing", group, ROUTE_SYSTEM, _fill_codes(phrase, rng), label) for phrase in phrases
        ]
    for group, messages, fact in TONE:
        rows += [
            _sft_row("tone", group, TONE_SYSTEM, f"Fact: {fact}\nCustomer: {text}", _house_style(fact))
            for text in messages
        ]
    return rows


def build_dpo(rng: random.Random) -> list[dict[str, Any]]:
    rows = []
    for group, messages, fact in TONE:
        for text, (style, rejected) in zip(messages, REJECTED_STYLES, strict=True):
            rows.append(
                {
                    "task": style,
                    "group": group,
                    "prompt": [
                        {"role": "system", "content": TONE_SYSTEM},
                        {"role": "user", "content": f"Fact: {fact}\nCustomer: {text}"},
                    ],
                    "chosen": [{"role": "assistant", "content": _house_style(fact)}],
                    "rejected": [{"role": "assistant", "content": rejected.format(fact=fact)}],
                }
            )
    rng.shuffle(rows)
    return rows


def split_rows(
    rows: list[dict[str, Any]], rng: random.Random, by: Literal["group", "row"] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if (by or SPLIT_BY) == "row":
        shuffled = rng.sample(rows, len(rows))
        cut = round(len(rows) * VALIDATION_SHARE)
        return shuffled[cut:], shuffled[:cut]
    # Hold out whole scenarios, and at least one per label, so that every route is represented in validation.
    by_label: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        label = _label(row)
        if row["group"] not in by_label[label]:
            by_label[label].append(row["group"])
    held_out: set[str] = set()
    for groups in by_label.values():
        if len(groups) > 1:
            held_out |= set(rng.sample(groups, max(1, round(len(groups) * VALIDATION_SHARE))))
    return [r for r in rows if r["group"] not in held_out], [r for r in rows if r["group"] in held_out]


def _label(row: dict[str, Any]) -> str:
    return json.loads(row["messages"][-1]["content"])["route"] if row["task"] == "routing" else "text"


def _sft_row(task: str, group: str, system: str, user: str, assistant: str) -> dict[str, Any]:
    messages = [("system", system), ("user", user), ("assistant", assistant)]
    return {"task": task, "group": group, "messages": [{"role": r, "content": c} for r, c in messages]}


def _house_style(fact: str) -> str:
    return f"{OPENING} {fact} {CLOSING}"


def _fill_codes(phrase: str, rng: random.Random) -> str:
    known = {str(row[0]) for row in (*PACKAGES, *INVOICES, *CLIENTS)}
    while True:
        text = phrase.format(
            awb=f"AWB-{rng.randint(1000, 9999)}-{rng.choice(['SDQ', 'STI', 'PUJ', 'MIA'])}",
            inv=f"INV-2026-{rng.randint(1000, 9999)}",
            cl=f"CL-{rng.randint(2000, 9999)}",
        )
        if not any(code in text for code in known):
            return text


# --- checking --------------------------------------------------------------------------------------------------


def user_text(row: dict[str, Any]) -> str:
    turns = row.get("messages") or row.get("prompt") or []
    return next((str(m.get("content", "")) for m in reversed(turns) if m.get("role") == "user"), "")


def mask_codes(text: str) -> str:
    """ "Where is AWB-1111-SDQ?" and "Where is AWB-2222-STI?" are the same training example."""
    for pattern, label in ((TRACKING_RE, "awbcode"), (INVOICE_RE, "invcode"), (CLIENT_RE, "clientcode")):
        text = pattern.sub(label, text)
    return " ".join(re.findall(r"\w+", text.lower()))


def similarity(a: str, b: str) -> float:
    first, second = set(mask_codes(a).split()), set(mask_codes(b).split())
    return len(first & second) / len(first | second) if first | second else 1.0


def check_format(rows: list[dict[str, Any]], kind: str) -> list[Issue]:
    problems: dict[str, list[str]] = defaultdict(list)
    for number, row in enumerate(rows, start=1):
        for problem in _sft_problems(row) if kind == "sft" else _dpo_problems(row):
            problems[problem].append(f"row {number}: {user_text(row)[:80]}")
    return [
        Issue(severity="error", check="format", message=m, examples=found[:3])
        for m, found in problems.items()
    ]


def _sft_problems(row: dict[str, Any]) -> list[str]:
    messages = row.get("messages")
    if not isinstance(messages, list) or len(messages) < 2:
        return ["`messages` must be a list with at least a user and an assistant turn"]
    problems = _message_problems(messages)
    roles = [m.get("role") for m in messages]
    turns = roles[1:] if roles[0] == "system" else roles
    if any(role != ("user" if i % 2 == 0 else "assistant") for i, role in enumerate(turns)):
        problems.append("roles must alternate user / assistant after an optional system message")
    if roles[-1] != "assistant":
        problems.append("the last message must be the assistant answer: it is what the loss is computed on")
    if row.get("task") == "routing" and not problems:
        try:
            RouteReply.model_validate_json(messages[-1]["content"])
        except ValidationError:
            problems.append("a routing label does not match the RouteReply schema used in production")
    return problems


def _dpo_problems(row: dict[str, Any]) -> list[str]:
    problems = []
    for field in ("prompt", "chosen", "rejected"):
        if not isinstance(row.get(field), list) or not row[field]:
            problems.append(f"`{field}` must be a non-empty list of messages")
        else:
            problems += _message_problems(row[field])
    if problems:
        return problems
    if (
        row["prompt"][-1]["role"] != "user"
        or row["chosen"][0]["role"] != "assistant"
        or row["rejected"][0]["role"] != "assistant"
    ):
        problems.append(
            "DPO needs a prompt that ends with a user turn and assistant turns in chosen and rejected"
        )
    if row["chosen"] == row["rejected"]:
        problems.append("chosen and rejected are identical, so the pair carries no preference")
    return problems


def _message_problems(messages: list[Any]) -> list[str]:
    if not all(isinstance(m, dict) and {"role", "content"} <= m.keys() for m in messages):
        return ["every message needs `role` and `content`"]
    return ["a message is empty"] if any(not str(m["content"]).strip() for m in messages) else []


def check_leakage(train: list[dict[str, Any]], val: list[dict[str, Any]]) -> tuple[list[Issue], int]:
    exact, near, same_group = [], [], []
    train_masked = {mask_codes(user_text(row)) for row in train}
    train_groups = {row.get("group") for row in train} - {None}
    for row in val:
        text = user_text(row)
        if mask_codes(text) in train_masked:
            exact.append(text)
            continue
        closest = max(train, key=lambda other: similarity(text, user_text(other)), default=None)
        if closest and similarity(text, user_text(closest)) >= NEAR_DUPLICATE_JACCARD:
            near.append(f"{text!r} ~ {user_text(closest)!r}")
        elif row.get("group") in train_groups:
            same_group.append(text)
    issues = []
    if exact:
        issues.append(
            Issue(
                severity="error",
                check="leakage",
                message=f"{len(exact)} validation rows also exist in train (codes masked)",
                examples=exact[:3],
            )
        )
    if near:
        issues.append(
            Issue(
                severity="error",
                check="leakage",
                message=f"{len(near)} validation rows are near-duplicates of a training row",
                examples=near[:3],
            )
        )
    if same_group:
        issues.append(
            Issue(
                severity="error",
                check="leakage",
                message=f"{len(same_group)} validation rows share their scenario with train",
                examples=same_group[:3],
            )
        )
    return issues, len(exact) + len(near) + len(same_group)


def check_live_facts(rows: list[dict[str, Any]]) -> list[Issue]:
    """Real tracking codes or invoice numbers in training data: volatile, and possibly personal, facts in the weights."""
    known = {str(row[0]) for row in (*PACKAGES, *INVOICES, *CLIENTS)}
    found = [user_text(row)[:80] for row in rows if any(code in json.dumps(row) for code in known)]
    if not found:
        return []
    return [
        Issue(
            severity="error",
            check="live_facts",
            message=f"{len(found)} rows contain live database records; use a tool for those, not training",
            examples=found[:3],
        )
    ]


def check_length_bias(rows: list[dict[str, Any]]) -> list[Issue]:
    longer = sum(
        count_tokens(r["chosen"][0]["content"]) > count_tokens(r["rejected"][0]["content"]) for r in rows
    )
    share = longer / len(rows)
    if share <= 0.8:
        return []
    return [
        Issue(
            severity="warning",
            check="length_bias",
            message=f"the chosen answer is longer in {share:.0%} of pairs; DPO may simply learn to write more",
        )
    ]


def row_tokens(row: dict[str, Any]) -> int:
    base = sum(count_tokens(m["content"]) for m in row.get("messages") or row.get("prompt") or [])
    # A DPO row is trained as prompt+chosen and prompt+rejected; the longer one has to fit.
    sides = [sum(count_tokens(m["content"]) for m in row.get(side, [])) for side in ("chosen", "rejected")]
    return base + max(sides)


def token_stats(rows: list[dict[str, Any]]) -> SplitStats:
    lengths = [float(row_tokens(row)) for row in rows]
    edges = [0, 32, 64, 96, 128, 192, 256, 512]
    histogram = [
        (f"{low}-{high - 1}", sum(low <= n < high for n in lengths))
        for low, high in zip(edges, edges[1:], strict=False)
    ]
    histogram.append(("512+", sum(n >= 512 for n in lengths)))
    return SplitStats(
        rows=len(rows), tokens_min=min(lengths, default=0), tokens_p50=percentile(lengths, 50),
        tokens_p95=percentile(lengths, 95), tokens_max=max(lengths, default=0), histogram=histogram,
    )  # fmt: skip


def routing_baselines(
    train: list[dict[str, Any]], val: list[dict[str, Any]]
) -> tuple[float | None, float | None]:
    """How far you get on validation without learning anything: copy the closest row, or repeat the top label."""
    known = [row for row in train if row.get("task") == "routing"]
    asked = [row for row in val if row.get("task") == "routing"]
    if not known or not asked:
        return None, None
    labels = [_label(row) for row in known]
    majority = max(sorted(set(labels)), key=labels.count)
    copied = sum(
        _label(max(known, key=lambda k: similarity(user_text(row), user_text(k)))) == _label(row)
        for row in asked
    )
    return round(copied / len(asked), 3), round(sum(_label(row) == majority for row in asked) / len(asked), 3)


def validate(
    kind: Literal["sft", "dpo"], train: list[dict[str, Any]], val: list[dict[str, Any]]
) -> DatasetReport:
    rows = train + val
    issues = check_format(rows, kind)
    if not train or not val:
        issues.append(Issue(severity="error", check="format", message="both splits need at least one row"))
    leaked, copy_score, majority = 0, None, None
    if not issues:  # the other checks assume well-formed rows
        leakage, leaked = check_leakage(train, val)
        issues += leakage + check_live_facts(rows)
        if kind == "sft":
            copy_score, majority = routing_baselines(train, val)
        else:
            issues += check_length_bias(rows)
        too_long = sum(row_tokens(row) > MAX_TOKENS for row in rows)
        if too_long:
            issues.append(
                Issue(
                    severity="warning",
                    check="length",
                    message=f"{too_long} rows exceed {MAX_TOKENS} tokens and lose the end of their answer",
                )
            )
    well_formed = not any(issue.check == "format" for issue in issues)
    return DatasetReport(
        kind=kind, split_by=SPLIT_BY, ok=not any(i.severity == "error" for i in issues),
        stats={"train": token_stats(train), "val": token_stats(val)} if well_formed else {},
        leaked_rows=leaked, neighbour_baseline=copy_score, majority_baseline=majority, issues=issues,
    )  # fmt: skip


# --- files -----------------------------------------------------------------------------------------------------

Splits = dict[str, list[dict[str, Any]]]


def build_all(split_by: Literal["group", "row"] | None = None) -> dict[str, Splits]:
    datasets: dict[str, Splits] = {}
    for kind, builder in (("sft", build_sft), ("dpo", build_dpo)):
        rng = random.Random(SEED)
        train, val = split_rows(builder(rng), rng, split_by)
        datasets[kind] = {"train": train, "val": val}
    return datasets


def write_jsonl(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}, line {number}: not valid JSON ({exc.msg})") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path.name}, line {number}: expected a JSON object")
        rows.append(row)
    return rows


def dataset_path(settings: Settings, kind: str, split: str) -> Path:
    return settings.path(settings.app.finetuning_dir) / f"{kind}_{split}.jsonl"


def print_dataset_report(report: DatasetReport) -> None:
    print(
        f"\n{report.kind.upper()}  split by {report.split_by}  ->  {'OK' if report.ok else 'PROBLEMS FOUND'}"
    )
    for split, s in report.stats.items():
        print(
            f"  {split:<6}{s.rows:>4} rows   tokens min/p50/p95/max: {s.tokens_min:g}/{s.tokens_p50:g}/{s.tokens_p95:g}/{s.tokens_max:g}"
        )
    if report.neighbour_baseline is not None:
        print(f"  leaked validation rows: {report.leaked_rows}")
        print(
            f"  routing accuracy without learning: copy closest row {report.neighbour_baseline:.0%}, always top label {report.majority_baseline:.0%}"
        )
    for issue in report.issues:
        print(f"  [{issue.severity}] {issue.check}: {issue.message}")
        for example in issue.examples:
            print(f"      {example!r}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--check-only", action="store_true", help="validate the existing files without rebuilding them"
    )
    args = parser.parse_args()
    settings = load_settings()
    if not args.check_only:
        for kind, splits in build_all().items():
            for split, rows in splits.items():
                write_jsonl(rows, dataset_path(settings, kind, split))
    ok = True
    for kind in ("sft", "dpo"):
        try:
            train, val = (read_jsonl(dataset_path(settings, kind, split)) for split in ("train", "val"))
        except (FileNotFoundError, ValueError) as exc:
            sys.exit(str(exc))
        report = validate("sft" if kind == "sft" else "dpo", train, val)
        print_dataset_report(report)
        ok = ok and report.ok
    print(f"\nFiles: {settings.path(settings.app.finetuning_dir)}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
