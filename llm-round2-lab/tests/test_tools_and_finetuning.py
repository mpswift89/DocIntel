from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.config import Settings
from app.finetuning.compare_baseline import compare_boundaries
from app.finetuning.dataset_builder import build_all, mask_codes, read_jsonl, validate
from app.finetuning.train_lora import (
    Architecture,
    base_parameters,
    estimate_memory,
    load_job,
    lora_parameters,
    render_chatml,
)
from app.tools.courier_tools import CourierTools, ToolInputError


@pytest.fixture
def tools(settings: Settings) -> CourierTools:
    return CourierTools(settings.path(settings.app.db_path), settings.app.as_of_date)


# --- SQL tools ---


def test_near_miss_codes_are_not_confused(tools: CourierTools) -> None:
    assert "held by customs" in tools.get_package_status("awb 9941 sdq").text
    assert "delivered" in tools.get_package_status("AWB-9914-SDQ").text


def test_partial_payment_and_overdue_math(tools: CourierTools) -> None:
    text = tools.get_invoice("INV-2026-0421").text
    assert "RD$500.00" in text and "overdue by 13 days" in text
    assert "not overdue" in tools.get_invoice("INV-2026-0442").text
    assert "fully paid" in tools.get_invoice("INV-2026-0389").text


@pytest.mark.parametrize("bad", ["", "AWB-1-SDQ", "AWB-9941-SDQ' OR '1'='1", "9941"])
def test_malformed_codes_are_rejected(tools: CourierTools, bad: str) -> None:
    with pytest.raises(ToolInputError):
        tools.get_package_status(bad)


def test_missing_and_foreign_rows_look_the_same(tools: CourierTools) -> None:
    foreign = tools.get_invoice("INV-2026-0421", client_code="CL-1001")
    missing = tools.get_invoice("INV-2026-9999", client_code="CL-1001")
    assert not foreign.ok and foreign.text.replace("0421", "9999") == missing.text


def test_connection_is_read_only(tools: CourierTools) -> None:
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        tools._query("DELETE FROM packages", [])


def test_database_errors_stay_internal(settings: Settings, tmp_path: Path) -> None:
    result = CourierTools(tmp_path / "missing.db", settings.app.as_of_date).get_package_status("AWB-9941-SDQ")
    assert not result.ok and "missing.db" not in result.text and result.error


# --- datasets ---


def test_default_datasets_are_clean_and_deterministic() -> None:
    first, second = build_all(), build_all()
    assert first == second
    for kind in ("sft", "dpo"):
        report = validate(kind, first[kind]["train"], first[kind]["val"])  # type: ignore[arg-type]
        assert report.ok and report.leaked_rows == 0, report.issues


def test_row_split_leaks_and_inflates_the_copy_baseline() -> None:
    clean, leaky = build_all("group")["sft"], build_all("row")["sft"]
    good, bad = validate("sft", clean["train"], clean["val"]), validate("sft", leaky["train"], leaky["val"])
    assert bad.leaked_rows > 0 and not bad.ok
    assert (
        bad.neighbour_baseline
        and good.neighbour_baseline
        and bad.neighbour_baseline > good.neighbour_baseline + 0.3
    )


def test_same_question_with_another_code_is_a_duplicate() -> None:
    assert mask_codes("Where is AWB-1111-SDQ?") == mask_codes("where is awb 2222 sti")

    def row(text: str) -> dict[str, object]:
        turns = [{"role": "user", "content": text}, {"role": "assistant", "content": "ok"}]
        return {"task": "tone", "messages": turns}

    report = validate("sft", [row("Where is AWB-1111-SDQ?")], [row("Where is AWB-2222-STI?")])
    assert report.leaked_rows == 1


@pytest.mark.parametrize(
    "messages,problem",
    [
        ([{"role": "user", "content": "hi"}], "at least a user and an assistant"),
        ([{"role": "user", "content": "hi"}, {"role": "user", "content": "x"}], "alternate"),
        ([{"role": "user", "content": "hi"}, {"role": "assistant", "content": " "}], "empty"),
        ([{"role": "user"}, {"role": "assistant", "content": "x"}], "`role` and `content`"),
    ],
)
def test_format_errors_are_found(messages: list[dict[str, str]], problem: str) -> None:
    ok = {
        "task": "tone",
        "messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}],
    }
    report = validate("sft", [{"task": "tone", "messages": messages}], [ok])
    assert not report.ok and any(problem in issue.message for issue in report.issues)


def test_identical_dpo_pair_and_live_records_are_errors() -> None:
    def pair(chosen: str, rejected: str, user: str) -> dict[str, object]:
        return {
            "prompt": [{"role": "user", "content": user}],
            "chosen": [{"role": "assistant", "content": chosen}],
            "rejected": [{"role": "assistant", "content": rejected}],
        }

    assert any(
        "identical" in i.message for i in validate("dpo", [pair("a", "a", "x")], [pair("a", "b", "y")]).issues
    )
    live = validate("dpo", [pair("a", "b", "Where is AWB-9941-SDQ?")], [pair("a", "b", "fee")])
    assert any(i.check == "live_facts" for i in live.issues)


def test_broken_jsonl_names_the_line(tmp_path: Path) -> None:
    path = tmp_path / "x.jsonl"
    path.write_text('{"a": 1}\n{oops}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        read_jsonl(path)


# --- LoRA arithmetic ---


def test_lora_parameter_formula_by_hand() -> None:
    arch = Architecture(
        hidden_size=8, num_hidden_layers=2, num_attention_heads=2, num_key_value_heads=1, intermediate_size=16,
        vocab_size=100, tie_word_embeddings=True,
    )  # fmt: skip
    assert lora_parameters(arch, r=4, targets=["q_proj"]) == 2 * 4 * (8 + 8)
    assert lora_parameters(arch, r=4, targets=["v_proj"]) == 2 * 4 * (8 + 4)
    with pytest.raises(ValueError, match="unknown target modules"):
        lora_parameters(arch, 4, ["nope"])


def test_counts_match_the_real_model() -> None:
    """Reference values were read from Qwen2.5-1.5B-Instruct with peft 0.22."""
    job = load_job("configs/lora_example.yaml")
    assert lora_parameters(job.model.architecture, 16, job.lora.target_modules) == 18_464_768
    assert base_parameters(job.model.architecture) == pytest.approx(1_543_714_304, rel=1e-3)


def test_quantization_reduces_only_the_base_weights() -> None:
    job = load_job("configs/lora_example.yaml")
    full = estimate_memory(job, 128)
    job.quantization.load_in_4bit = True
    small = estimate_memory(job, 128)
    assert small.base_weights_gb < full.base_weights_gb / 3 and small.activations_gb == full.activations_gb


def test_chatml_rendering() -> None:
    assert (
        render_chatml([{"role": "user", "content": "hi"}], True)
        == "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n"
    )


def test_boundaries_between_techniques(settings: Settings) -> None:
    report = compare_boundaries(settings)
    after = {(row.task, row.approach): row.after_change for row in report.freshness}
    assert after == {
        ("live_status", "sql_tool"): True, ("live_status", "rag"): False, ("live_status", "sft"): False,
        ("policy_change", "rag"): True, ("policy_change", "prompt_only"): False, ("policy_change", "sft"): False,
    }  # fmt: skip
    assert "stand-in" in report.tuned_model
