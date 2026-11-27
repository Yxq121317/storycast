"""QLoRA fine-tuning script for the character-recognition task.

Status on the demo machine: **not executed** — there is no GPU (and the training
extras are not installed), which is exactly why the script has a dependency-free
``--dry-run`` mode that validates the dataset and prints the full configuration.
``docs/training.md`` documents the real run on a GPU host.

Hardware / memory guidance (4-bit NF4 QLoRA, batch size 1, grad-accum 8,
max sequence length 2048):

===============  ==================  ==========================
base model       GPU memory (4-bit)  practical GPU
===============  ==================  ==========================
Qwen2.5-0.5B     ~4 GB               RTX 3060 12G
Qwen2.5-1.5B     ~6-8 GB             RTX 3060 12G / 4060 Ti 16G
Qwen2.5-7B       ~14-16 GB           RTX 4080 16G / A10 24G
Qwen2.5-14B      ~24-28 GB           A10 24G (紧) / A100 40G
===============  ==================  ==========================

Quick start (GPU host)::

    pip install -r backend/requirements-train.txt
    cd backend
    python -m storycast.training.prepare_dataset --output .data/training/dataset.jsonl
    python -m storycast.training.train_qlora --dataset .data/training/dataset.jsonl \
        --base-model Qwen/Qwen2.5-1.5B-Instruct --output-dir .data/training/adapter

Dataset format (produced by ``prepare_dataset``): one JSON object per line with
``messages`` = ``[system, user, assistant]``; the assistant content is a JSON
string (the character label).  ``format_example`` renders the conversation with
the tokenizer chat template when available and falls back to a plain-text template
otherwise, so the same data works with any chat/instruct base model.

The script intentionally imports ``torch`` / ``transformers`` / ``peft`` /
``trl`` / ``bitsandbytes`` lazily inside :func:`train` — importing this module
(or running ``--dry-run``) needs nothing beyond the runtime requirements.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger("storycast.training.train_qlora")

DEFAULT_MODEL = "Qwen/Qwen2.5-1.5B-Instruct"
DEFAULT_OUTPUT_DIR = "backend/.data/training/adapter"

#: LoRA adapter hyper-parameters (r/alpha ratio 1:2 is a good default for NER-ish tasks).
DEFAULT_LORA: dict[str, Any] = {
    "r": 16,
    "lora_alpha": 32,
    "lora_dropout": 0.05,
    "bias": "none",
    "task_type": "CAUSAL_LM",
    "target_modules": [
        "q_proj",
        "k_proj",
        "v_proj",
        "o_proj",
        "gate_proj",
        "up_proj",
        "down_proj",
    ],
}

#: 4-bit quantization configuration (bitsandbytes NF4 + double quant).
QUANT_CONFIG: dict[str, Any] = {
    "load_in_4bit": True,
    "bnb_4bit_quant_type": "nf4",
    "bnb_4bit_compute_dtype": "bfloat16",
    "bnb_4bit_use_double_quant": True,
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse training hyper-parameters."""
    parser = argparse.ArgumentParser(
        prog="python -m storycast.training.train_qlora",
        description="StoryCast 角色识别 QLoRA 微调（PEFT + transformers + trl；无 GPU 时请用 --dry-run）",
    )
    parser.add_argument("--dataset", default="backend/.data/training/dataset.jsonl", help="prepare_dataset 产出的 JSONL")
    parser.add_argument("--base-model", default=DEFAULT_MODEL, help="HuggingFace 基座模型 id")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help="adapter 输出目录")
    parser.add_argument("--epochs", type=float, default=3.0)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--grad-accum", type=int, default=8)
    parser.add_argument("--learning-rate", type=float, default=2e-4)
    parser.add_argument("--weight-decay", type=float, default=0.01)
    parser.add_argument("--warmup-ratio", type=float, default=0.03)
    parser.add_argument("--max-seq-len", type=int, default=2048)
    parser.add_argument("--logging-steps", type=int, default=5)
    parser.add_argument("--save-steps", type=int, default=50)
    parser.add_argument("--lora-r", type=int, default=DEFAULT_LORA["r"])
    parser.add_argument("--lora-alpha", type=int, default=DEFAULT_LORA["lora_alpha"])
    parser.add_argument("--lora-dropout", type=float, default=DEFAULT_LORA["lora_dropout"])
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--resume-from-checkpoint", default="", help="可选：从 checkpoint 恢复")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="不导入 torch/训练依赖，只校验数据集并打印配置（无 GPU 机器的推荐用法）",
    )
    return parser.parse_args(argv)


def load_dataset(path: str | Path) -> list[dict[str, Any]]:
    """Load and validate the ``messages`` JSONL produced by ``prepare_dataset``."""
    path = Path(path)
    if not path.exists():
        raise ValueError(f"dataset not found: {path} (先运行 python -m storycast.training.prepare_dataset)")
    cases: list[dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON on line {line_no}: {exc}") from exc
        messages = case.get("messages")
        if not isinstance(messages, list) or len(messages) < 3:
            raise ValueError(f"line {line_no}: expected messages list with system/user/assistant")
        roles = [str(message.get("role")) for message in messages]
        if roles != ["system", "user", "assistant"]:
            raise ValueError(f"line {line_no}: unexpected roles {roles}")
        cases.append(case)
    if not cases:
        raise ValueError(f"dataset is empty: {path}")
    return cases


def format_example(case: dict[str, Any], tokenizer: Any | None = None) -> str:
    """Render one case into a training string.

    Uses the model chat template when a tokenizer is supplied (the normal path),
    otherwise a readable plain-text template for inspection/tests.
    """
    messages = case["messages"]
    if tokenizer is not None and hasattr(tokenizer, "apply_chat_template"):
        return str(
            tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=False,
            )
        )
    parts: list[str] = []
    for message in messages:
        role = str(message.get("role"))
        content = str(message.get("content") or "")
        header = {"system": "### System", "user": "### User", "assistant": "### Assistant"}.get(role, f"### {role}")
        parts.append(f"{header}\n{content}")
    return "\n\n".join(parts)


def training_config(args: argparse.Namespace) -> dict[str, Any]:
    """Build the JSON-safe config snapshot printed in ``--dry-run`` mode."""
    return {
        "base_model": args.base_model,
        "dataset": str(args.dataset),
        "output_dir": str(args.output_dir),
        "quantization": QUANT_CONFIG,
        "lora": {
            **DEFAULT_LORA,
            "r": args.lora_r,
            "lora_alpha": args.lora_alpha,
            "lora_dropout": args.lora_dropout,
        },
        "training": {
            "num_train_epochs": args.epochs,
            "per_device_train_batch_size": args.batch_size,
            "gradient_accumulation_steps": args.grad_accum,
            "learning_rate": args.learning_rate,
            "weight_decay": args.weight_decay,
            "warmup_ratio": args.warmup_ratio,
            "max_seq_length": args.max_seq_len,
            "logging_steps": args.logging_steps,
            "save_steps": args.save_steps,
            "seed": args.seed,
            "lr_scheduler_type": "cosine",
            "optim": "paged_adamw_8bit",
            "bf16": True,
            "gradient_checkpointing": True,
        },
    }


def _import_training_stack() -> dict[str, Any]:
    """Import the heavy training stack lazily with an actionable error message."""
    try:
        import torch
        from datasets import Dataset
        from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
        from transformers import (
            AutoModelForCausalLM,
            AutoTokenizer,
            BitsAndBytesConfig,
            DataCollatorForLanguageModeling,
            Trainer,
            TrainingArguments,
        )
    except ImportError as exc:  # pragma: no cover - depends on optional extras
        raise RuntimeError(
            "训练依赖未安装。请先 `pip install -r backend/requirements-train.txt`，"
            "无 GPU 时改用 `python -m storycast.training.train_qlora --dry-run`。"
        ) from exc
    return {
        "torch": torch,
        "Dataset": Dataset,
        "LoraConfig": LoraConfig,
        "get_peft_model": get_peft_model,
        "prepare_model_for_kbit_training": prepare_model_for_kbit_training,
        "AutoModelForCausalLM": AutoModelForCausalLM,
        "AutoTokenizer": AutoTokenizer,
        "BitsAndBytesConfig": BitsAndBytesConfig,
        "DataCollatorForLanguageModeling": DataCollatorForLanguageModeling,
        "Trainer": Trainer,
        "TrainingArguments": TrainingArguments,
    }


def train(args: argparse.Namespace) -> None:  # pragma: no cover - requires GPU + optional deps
    """Run QLoRA fine-tuning and save the adapter (GPU host only)."""
    stack = _import_training_stack()
    torch = stack["torch"]
    if not torch.cuda.is_available():
        raise RuntimeError(
            "未检测到 CUDA GPU：本机不执行训练。"
            "请在有 GPU 的机器上运行，或先用 --dry-run 校验数据与超参。"
        )

    cases = load_dataset(args.dataset)
    logger.info("loaded %d training cases from %s", len(cases), args.dataset)

    tokenizer = stack["AutoTokenizer"].from_pretrained(args.base_model, trust_remote_code=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    quant_config = stack["BitsAndBytesConfig"](
        load_in_4bit=QUANT_CONFIG["load_in_4bit"],
        bnb_4bit_quant_type=QUANT_CONFIG["bnb_4bit_quant_type"],
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=QUANT_CONFIG["bnb_4bit_use_double_quant"],
    )
    model = stack["AutoModelForCausalLM"].from_pretrained(
        args.base_model,
        quantization_config=quant_config,
        device_map="auto",
        trust_remote_code=True,
    )
    model = stack["prepare_model_for_kbit_training"](model)
    lora_config = stack["LoraConfig"](
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=args.lora_dropout,
        bias=DEFAULT_LORA["bias"],
        task_type=DEFAULT_LORA["task_type"],
        target_modules=list(DEFAULT_LORA["target_modules"]),
    )
    model = stack["get_peft_model"](model, lora_config)
    model.print_trainable_parameters()

    rendered = [format_example(case, tokenizer) for case in cases]

    def tokenize(batch: dict[str, list[str]]) -> dict[str, Any]:
        encoded = tokenizer(
            batch["text"],
            truncation=True,
            max_length=args.max_seq_len,
            padding=False,
        )
        encoded["labels"] = [list(ids) for ids in encoded["input_ids"]]
        return encoded

    dataset = stack["Dataset"].from_dict({"text": rendered}).map(tokenize, batched=True, remove_columns=["text"])
    training_args = stack["TrainingArguments"](
        output_dir=args.output_dir,
        num_train_epochs=args.epochs,
        per_device_train_batch_size=args.batch_size,
        gradient_accumulation_steps=args.grad_accum,
        learning_rate=args.learning_rate,
        weight_decay=args.weight_decay,
        warmup_ratio=args.warmup_ratio,
        lr_scheduler_type="cosine",
        optim="paged_adamw_8bit",
        bf16=True,
        logging_steps=args.logging_steps,
        save_steps=args.save_steps,
        save_total_limit=2,
        gradient_checkpointing=True,
        report_to=[],
        seed=args.seed,
        resume_from_checkpoint=args.resume_from_checkpoint or None,
    )
    collator = stack["DataCollatorForLanguageModeling"](tokenizer=tokenizer, mlm=False)
    trainer = stack["Trainer"](
        model=model,
        args=training_args,
        train_dataset=dataset,
        data_collator=collator,
    )
    trainer.train()
    Path(args.output_dir).mkdir(parents=True, exist_ok=True)
    model.save_pretrained(args.output_dir)
    tokenizer.save_pretrained(args.output_dir)
    logger.info("adapter saved to %s", args.output_dir)
    print(json.dumps({"ok": True, "adapter": str(args.output_dir), "cases": len(cases)}, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    """Entry point: ``--dry-run`` validates data/config, otherwise trains."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    args = parse_args(argv)

    if args.dry_run:
        try:
            cases = load_dataset(args.dataset)
        except (OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        sample = format_example(cases[0])
        payload = {
            "ok": True,
            "mode": "dry-run",
            "cases": len(cases),
            "sample_chars": len(sample),
            "sample_preview": sample[:400],
            "config": training_config(args),
            "gpu_note": "本机不执行训练（无 GPU / 未安装训练依赖）。在 GPU 机器上安装 requirements-train.txt 后去掉 --dry-run 运行。",
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    try:
        train(args)
    except RuntimeError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    sys.exit(main())
