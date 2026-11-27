"""CLI entry point: build the character-recognition LoRA dataset.

Usage::

    cd backend
    python -m storycast.training.prepare_dataset                     # all confirmed books
    python -m storycast.training.prepare_dataset --book-id bk_xxx    # one book
    python -m storycast.training.prepare_dataset --output .data/training/dataset.jsonl
    python -m storycast.training.prepare_dataset --check             # validate an existing JSONL

The command prints the :class:`TrainingDatasetReport` as JSON so it can be piped
into a demo log or a CI artifact; it never requires a GPU or network access.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..config import Settings, get_settings
from ..storage.db import get_storage
from .data import DATASET_FILENAME, build_dataset, load_cases, load_latest_report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        prog="python -m storycast.training.prepare_dataset",
        description="构建 StoryCast 角色识别 LoRA 指令数据集（含漏角色/角色合并/别名/关系混淆长尾样本）",
    )
    parser.add_argument("--book-id", default="", help="只导出指定书籍；留空导出全部书籍")
    parser.add_argument("--output", default="", help=f"JSONL 输出路径（默认 <data_dir>/training/{DATASET_FILENAME}）")
    parser.add_argument("--check", action="store_true", help="只校验一个已存在的 JSONL 数据集，不重新构建")
    parser.add_argument("--stats", action="store_true", help="额外打印最近一次构建的报告（若存在）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the dataset builder (or ``--check`` validation) and print a JSON report."""
    args = parse_args(argv)
    settings: Settings = get_settings()

    if args.check:
        target = Path(args.output) if args.output else Path(settings.data_dir) / "training" / DATASET_FILENAME
        try:
            cases = load_cases(target)
        except (OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "path": str(target), "cases": len(cases)}, ensure_ascii=False, indent=2))
        return 0

    storage = get_storage(settings)
    report = build_dataset(
        settings,
        storage,
        book_id=args.book_id,
        output_path=args.output or None,
    )
    payload = {"ok": True, **report.model_dump(mode="json")}
    if args.stats:
        latest = load_latest_report(settings)
        payload["latest"] = latest.model_dump(mode="json") if latest else None
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    sys.exit(main())
