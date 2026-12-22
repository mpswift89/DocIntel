"""LoRA / QLoRA training with transformers + peft + trl, and a --dry-run that needs none of them.

Role: turn the validated dataset into an adapter: a few MB of weights on top of a frozen base model.
Production failure mode: the training chat template differs from the one used for serving. The loss looks healthy and
    the deployed model rambles, because it never saw the serving format. --dry-run prints the exact rendered text.
Interview talking point: "LoRA freezes W and learns W + (alpha/r)·BA with small A and B. QLoRA also stores W in 4 bits.
    That fixes the memory problem, not the data problem: I spend my time on the dataset and the eval."

Usage:
    python -m app.finetuning.train_lora --dry-run                          # CPU, no ML packages needed
    python -m app.finetuning.train_lora                                    # needs `make setup-train` and a GPU
    python -m app.finetuning.train_lora --config configs/lora_smoke.yaml   # tiny real run on a laptop
    python -m app.finetuning.train_lora --method dpo --sft-adapter outputs/lora-support/sft
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.config import ROOT, load_settings
from app.finetuning.dataset_builder import (
    DatasetReport,
    build_all,
    dataset_path,
    print_dataset_report,
    read_jsonl,
    row_tokens,
    validate,
    write_jsonl,
)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Architecture(Strict):
    hidden_size: int
    num_hidden_layers: int
    num_attention_heads: int
    num_key_value_heads: int
    intermediate_size: int
    vocab_size: int
    tie_word_embeddings: bool


class ModelCfg(Strict):
    name: str
    architecture: Architecture


class LoraCfg(Strict):
    r: int = Field(ge=1)
    alpha: int = Field(ge=1)
    dropout: float = Field(ge=0, lt=1)
    target_modules: list[str] = Field(min_length=1)


class QuantCfg(Strict):
    load_in_4bit: bool


class TrainingCfg(Strict):
    output_dir: str
    max_seq_length: int = Field(ge=16)
    batch_size: int = Field(ge=1)
    gradient_accumulation: int = Field(ge=1)
    epochs: float = Field(gt=0)
    max_steps: int
    learning_rate: float = Field(gt=0)
    dpo_learning_rate: float = Field(gt=0)
    dpo_beta: float = Field(gt=0)
    warmup_share: float = Field(ge=0, lt=1)
    seed: int


class LoraJob(Strict):
    method: Literal["sft", "dpo"]
    model: ModelCfg
    lora: LoraCfg
    quantization: QuantCfg
    training: TrainingCfg


def load_job(path: str | Path) -> LoraJob:
    return LoraJob.model_validate(yaml.safe_load((ROOT / path).read_text(encoding="utf-8")))


# --- arithmetic you should be able to do on a whiteboard ---------------------------------------------------------


def module_shapes(arch: Architecture) -> dict[str, tuple[int, int]]:
    """(input, output) size of each linear layer inside one transformer block."""
    head = arch.hidden_size // arch.num_attention_heads
    kv = arch.num_key_value_heads * head  # grouped-query attention: fewer key/value heads than query heads
    return {
        "q_proj": (arch.hidden_size, arch.num_attention_heads * head),
        "k_proj": (arch.hidden_size, kv),
        "v_proj": (arch.hidden_size, kv),
        "o_proj": (arch.num_attention_heads * head, arch.hidden_size),
        "gate_proj": (arch.hidden_size, arch.intermediate_size),
        "up_proj": (arch.hidden_size, arch.intermediate_size),
        "down_proj": (arch.intermediate_size, arch.hidden_size),
    }


def lora_parameters(arch: Architecture, r: int, targets: list[str]) -> int:
    """A is (r x in) and B is (out x r), so one layer adds r * (in + out) parameters. The rank enters linearly."""
    shapes = module_shapes(arch)
    unknown = set(targets) - shapes.keys()
    if unknown:
        raise ValueError(f"unknown target modules: {sorted(unknown)}; choose from {sorted(shapes)}")
    return arch.num_hidden_layers * sum(r * sum(shapes[name]) for name in targets)


def base_parameters(arch: Architecture) -> int:
    """Weights of the frozen model. Ignores bias vectors, which are far below 1% of the total."""
    block = sum(rows * cols for rows, cols in module_shapes(arch).values()) + 2 * arch.hidden_size
    embeddings = arch.vocab_size * arch.hidden_size * (1 if arch.tie_word_embeddings else 2)
    return embeddings + arch.num_hidden_layers * block + arch.hidden_size


class MemoryEstimate(BaseModel):
    base_weights_gb: float
    adapter_and_optimizer_gb: float
    activations_gb: float
    logits_gb: float
    total_gb: float
    note: str = (
        "Rough estimate without gradient checkpointing. Add 1-2 GB for the CUDA runtime and fragmentation."
    )


def estimate_memory(job: LoraJob, tokens: int) -> MemoryEstimate:
    """`tokens` is the padded length of the longest row, capped at max_seq_length."""
    arch = job.model.architecture
    gb = 1024**3
    batch = job.training.batch_size * (
        2 if job.method == "dpo" else 1
    )  # DPO runs chosen and rejected together
    # 4-bit weights cost about 0.56 bytes per parameter once the quantization constants are included.
    weights = base_parameters(arch) * (0.56 if job.quantization.load_in_4bit else 2)
    # For each trainable float32 weight: value (4) + gradient (4) + two AdamW moments (8) = 16 bytes.
    trainable = lora_parameters(arch, job.lora.r, job.lora.target_modules) * 16
    # Tensors kept for the backward pass, in 16-bit: about 8 of hidden size and 3 of MLP size per layer and token.
    activations = (
        batch * tokens * arch.num_hidden_layers * (8 * arch.hidden_size + 3 * arch.intermediate_size) * 2
    )
    logits = batch * tokens * arch.vocab_size * 4  # easy to forget, and large for a 150k vocabulary
    parts = [value / gb for value in (weights, trainable, activations, logits)]
    return MemoryEstimate(
        base_weights_gb=round(parts[0], 2), adapter_and_optimizer_gb=round(parts[1], 2),
        activations_gb=round(parts[2], 2), logits_gb=round(parts[3], 2), total_gb=round(sum(parts), 2),
    )  # fmt: skip


def render_chatml(messages: list[dict[str, str]], add_generation_prompt: bool = False) -> str:
    """The ChatML layout used by Qwen, SmolLM and others. The real run uses the tokenizer's own template."""
    text = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages)
    return text + ("<|im_start|>assistant\n" if add_generation_prompt else "")


def render_example(job: LoraJob, messages: list[dict[str, str]]) -> tuple[str, str]:
    """Render with the model's own tokenizer when it is already on this machine, otherwise with plain ChatML."""
    try:
        from transformers import AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(job.model.name, local_files_only=True)
        return str(tokenizer.apply_chat_template(messages, tokenize=False)), f"tokenizer of {job.model.name}"
    except (ImportError, OSError, ValueError):
        return render_chatml(messages), "built-in ChatML (the model's tokenizer is not on this machine)"


def total_steps(job: LoraJob, rows: int) -> int:
    if job.training.max_steps > 0:
        return job.training.max_steps
    per_epoch = math.ceil(math.ceil(rows / job.training.batch_size) / job.training.gradient_accumulation)
    return max(1, math.ceil(per_epoch * job.training.epochs))


class DryRunReport(BaseModel):
    method: str
    model: str
    dataset: DatasetReport
    base_parameters: int
    trainable_parameters: int
    trainable_share: float
    scaling: float  # alpha / r
    adapter_size_mb: float
    longest_row_tokens: int
    truncated_rows: int
    steps: int
    memory: MemoryEstimate
    rendered_with: str
    rendered_example: str


Rows = list[dict[str, Any]]


def load_rows(method: Literal["sft", "dpo"]) -> tuple[Rows, Rows]:
    """Read the JSONL files, building them first if they do not exist yet."""
    settings = load_settings()
    paths = {split: dataset_path(settings, method, split) for split in ("train", "val")}
    if not all(path.exists() for path in paths.values()):
        built = build_all()[method]
        for split, path in paths.items():
            write_jsonl(built[split], path)
    return read_jsonl(paths["train"]), read_jsonl(paths["val"])


def dry_run(job: LoraJob) -> DryRunReport:
    train, val = load_rows(job.method)
    report = validate(job.method, train, val)
    first = train[0]
    messages = first["messages"] if job.method == "sft" else first["prompt"] + first["chosen"]
    rendered, renderer = render_example(job, messages)
    lengths = [
        row_tokens(row) + 5 * 3 for row in train + val
    ]  # about 5 template tokens for each of the 3 messages
    arch = job.model.architecture
    trainable = lora_parameters(arch, job.lora.r, job.lora.target_modules)
    base = base_parameters(arch)
    return DryRunReport(
        method=job.method, model=job.model.name, dataset=report, base_parameters=base, trainable_parameters=trainable,
        trainable_share=trainable / base, scaling=job.lora.alpha / job.lora.r,
        adapter_size_mb=round(trainable * 4 / 1024**2, 1), longest_row_tokens=max(lengths),
        truncated_rows=sum(n > job.training.max_seq_length for n in lengths), steps=total_steps(job, len(train)),
        memory=estimate_memory(job, min(max(lengths), job.training.max_seq_length)), rendered_with=renderer,
        rendered_example=rendered,
    )  # fmt: skip


def print_dry_run(report: DryRunReport) -> None:
    print(f"DRY RUN  method={report.method}  model={report.model}")
    print_dataset_report(report.dataset)
    print("\nLoRA")
    print(f"  frozen parameters     {report.base_parameters:>15,}")
    print(
        f"  trainable parameters  {report.trainable_parameters:>15,}  ({report.trainable_share:.2%} of the base model)"
    )
    print(f"  scaling alpha/r       {report.scaling:>15g}")
    print(f"  adapter file          {report.adapter_size_mb:>13,} MB")
    print(f"  optimizer steps       {report.steps:>15,}")
    print(
        f"  longest row           {report.longest_row_tokens:>15,} tokens; {report.truncated_rows} rows would be cut off"
    )
    print("\nGPU memory (GB)")
    for name, value in report.memory.model_dump(exclude={"note"}).items():
        print(f"  {name.removesuffix('_gb'):<24}{value:>8.2f}")
    print(f"  {report.memory.note}")
    print(f"\nFirst training example, rendered with {report.rendered_with}:\n{report.rendered_example}")


# --- the real run ------------------------------------------------------------------------------------------------


def train(job: LoraJob, sft_adapter: str | None = None) -> Path:
    try:
        import torch
        from datasets import Dataset
        from peft import LoraConfig, PeftModel
        from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
        from trl import DPOConfig, DPOTrainer, SFTConfig, SFTTrainer
    except ImportError as exc:
        sys.exit(
            f"Training needs the ML packages ({exc.name} is missing). Run `make setup-train`, or use --dry-run."
        )

    cfg = job.training
    cuda = torch.cuda.is_available()
    if job.quantization.load_in_4bit and not cuda:
        sys.exit(
            "QLoRA (load_in_4bit) needs an NVIDIA GPU. Set quantization.load_in_4bit to false or rent one."
        )
    train_rows, val_rows = load_rows(job.method)
    report = validate(job.method, train_rows, val_rows)
    if not report.ok:
        print_dataset_report(report)
        sys.exit("Training stopped: fix the dataset errors first.")

    bf16 = cuda and torch.cuda.is_bf16_supported()
    dtype = torch.bfloat16 if bf16 else torch.float16 if cuda else torch.float32
    quantization = None
    if job.quantization.load_in_4bit:
        quantization = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",  # 4-bit levels placed for normally distributed weights
            bnb_4bit_use_double_quant=True,  # also quantizes the scaling constants
            bnb_4bit_compute_dtype=dtype,  # the matrix products still run in 16 bits
        )
    tokenizer = AutoTokenizer.from_pretrained(job.model.name)
    model = AutoModelForCausalLM.from_pretrained(
        job.model.name, dtype=dtype, quantization_config=quantization
    )
    if sft_adapter:
        # DPO refines the SFT model: merge its adapter into the weights, then train a new one on top.
        model = PeftModel.from_pretrained(model, sft_adapter).merge_and_unload()

    lora = LoraConfig(
        r=job.lora.r, lora_alpha=job.lora.alpha, lora_dropout=job.lora.dropout,
        target_modules=job.lora.target_modules, task_type="CAUSAL_LM",
    )  # fmt: skip
    output = ROOT / cfg.output_dir / job.method
    shared: dict[str, Any] = {
        "output_dir": str(output),
        "max_length": cfg.max_seq_length,
        "per_device_train_batch_size": cfg.batch_size,
        "per_device_eval_batch_size": cfg.batch_size,
        "gradient_accumulation_steps": cfg.gradient_accumulation,
        "num_train_epochs": cfg.epochs,
        "max_steps": cfg.max_steps,
        "warmup_steps": round(cfg.warmup_share * total_steps(job, len(train_rows))),
        "logging_steps": 5,
        "eval_strategy": "epoch",
        "save_strategy": "no",
        "report_to": "none",
        "seed": cfg.seed,
        "bf16": bf16,
        "fp16": cuda and not bf16,
        "use_cpu": not cuda,
    }
    trainer: Any
    if job.method == "sft":
        # prompt/completion rows make trl compute the loss on the completion only.
        # TRY CHANGING: pass {"messages": row["messages"]} instead. The model is then also trained to write the system
        # prompt and the customer's question, which wastes capacity on text it will never have to produce.
        rows = [{"prompt": r["messages"][:-1], "completion": r["messages"][-1:]} for r in train_rows]
        held_out = [{"prompt": r["messages"][:-1], "completion": r["messages"][-1:]} for r in val_rows]
        trainer = SFTTrainer(
            model=model, args=SFTConfig(learning_rate=cfg.learning_rate, **shared), processing_class=tokenizer,
            train_dataset=Dataset.from_list(rows), eval_dataset=Dataset.from_list(held_out), peft_config=lora,
        )  # fmt: skip
    else:
        fields = ("prompt", "chosen", "rejected")
        rows = [{key: r[key] for key in fields} for r in train_rows]
        held_out = [{key: r[key] for key in fields} for r in val_rows]
        trainer = DPOTrainer(
            model=model, args=DPOConfig(learning_rate=cfg.dpo_learning_rate, beta=cfg.dpo_beta, **shared),
            processing_class=tokenizer, train_dataset=Dataset.from_list(rows), eval_dataset=Dataset.from_list(held_out),
            peft_config=lora,
        )  # fmt: skip

    trainable = sum(p.numel() for p in trainer.model.parameters() if p.requires_grad)
    expected = lora_parameters(job.model.architecture, job.lora.r, job.lora.target_modules)
    print(f"Trainable parameters: {trainable:,} (dry-run formula: {expected:,})")
    before = trainer.evaluate()["eval_loss"]
    trainer.train()
    after = trainer.evaluate()["eval_loss"]
    trainer.save_model(str(output))
    print(f"Validation loss: {before:.4f} -> {after:.4f}")
    print(f"Adapter saved to {output}")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--config", default="configs/lora_example.yaml")
    parser.add_argument("--method", choices=["sft", "dpo"], help="override the method in the config")
    parser.add_argument("--dry-run", action="store_true", help="validate everything on CPU without training")
    parser.add_argument("--sft-adapter", help="for DPO: start from this SFT adapter")
    args = parser.parse_args()
    job = load_job(args.config)
    if args.method:
        job.method = args.method
    if args.dry_run:
        report = dry_run(job)
        print_dry_run(report)
        sys.exit(0 if report.dataset.ok else 1)
    train(job, args.sft_adapter)


if __name__ == "__main__":
    main()
