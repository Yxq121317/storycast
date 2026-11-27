"""NER-style evaluation: character-level / entity-level precision-recall-F1.

Two complementary views of a character-recognition prediction
(``gold`` = teacher-confirmed labels, ``pred`` = extractor / fine-tuned model):

* **character-level** — multiset overlap of characters between the joined gold and
  predicted names.  It rewards partially right names (``小兔`` vs ``小兔子``) and
  is the metric used to track the LoRA fine-tune, which tends to fix boundaries
  rather than invent new names.
* **entity-level (span/fragment-level)** — set overlap of normalized names.  This
  is the strict business metric: a character is either identified or not.

Both report precision / recall / F1, with the usual empty-input conventions
(empty gold + empty prediction = perfect; a one-sided empty side scores F1 = 0).

``before/after`` evaluation protocol (also in ``docs/training.md``):

1. Freeze a golden JSONL (``{"id": ..., "characters": [...]}`` per line) from
   teacher-confirmed cards.
2. Run the extractor (``provider=mock`` for a smoke test, or the real model) and
   persist predictions in the same shape.
3. ``python -m storycast.training.evaluate --gold gold.jsonl --pred before.jsonl`` → baseline.
4. Re-run step 2 against the QLoRA adapter served by vLLM (``serve_vllm.py``).
5. ``--baseline before.jsonl --pred after.jsonl`` → per-metric deltas.  Numbers are
   only ever taken from the actual runs; this module never fabricates a "typical"
   improvement.  Slow-down expectations live in ``docs/training.md`` and are
   labelled as expectations until measured on the GPU machine.

CLI::

    cd backend
    python -m storycast.training.evaluate --gold gold.jsonl --pred before.jsonl
    python -m storycast.training.evaluate --gold gold.jsonl --pred after.jsonl --baseline before.jsonl
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

#: Punctuation stripped before character comparison (CJK + ASCII).
_PUNCTUATION = set("、，。；：！？,.;:!?()（）[]【】<>《》\"'“”‘’ \t\r\n—…·-")


def normalize_text(text: str) -> str:
    """Lowercase, strip punctuation/whitespace (keeps CJK characters)."""
    normalized = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(char for char in normalized if char not in _PUNCTUATION)


def normalize_name(name: str) -> str:
    """Normalize one entity name for set comparison."""
    return "".join(char for char in (name or "").strip().lower() if not char.isspace())


def _prf1(matched: float, predicted: float, gold: float) -> dict[str, float]:
    """Turn matched counts into precision/recall/F1 with empty-input conventions."""
    if predicted <= 0 and gold <= 0:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0, "matched": 0.0}
    precision = matched / predicted if predicted > 0 else 0.0
    recall = matched / gold if gold > 0 else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall > 0 else 0.0
    return {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "matched": float(matched),
    }


def char_level_prf1(gold_text: str, pred_text: str) -> dict[str, float]:
    """Multiset character-level precision/recall/F1 between two name strings."""
    gold = Counter(normalize_text(gold_text))
    pred = Counter(normalize_text(pred_text))
    matched = sum((gold & pred).values())
    return _prf1(matched, sum(pred.values()), sum(gold.values()))


def entity_prf1(gold_names: Iterable[str], pred_names: Iterable[str]) -> dict[str, float]:
    """Strict entity-level (fragment/span) precision/recall/F1 on normalized names."""
    gold = {normalize_name(name) for name in gold_names if normalize_name(name)}
    pred = {normalize_name(name) for name in pred_names if normalize_name(name)}
    return _prf1(len(gold & pred), len(pred), len(gold))


def _case_names(case: dict[str, Any]) -> list[str]:
    """Extract the character-name list from a gold/prediction case."""
    if isinstance(case.get("characters"), list):
        names: list[str] = []
        for item in case["characters"]:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict) and item.get("name"):
                names.append(str(item["name"]))
        return names
    if isinstance(case.get("names"), list):
        return [str(name) for name in case["names"]]
    return []


def _case_text(case: dict[str, Any]) -> str:
    if isinstance(case.get("text"), str) and case["text"]:
        return str(case["text"])
    return "、".join(_case_names(case))


def evaluate_cases(
    gold_cases: Sequence[dict[str, Any]],
    pred_cases: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Score predictions against gold cases (per-case + micro/macro aggregates).

    Args:
        gold_cases: ``[{"id": ..., "characters": [...]}]`` (teacher labels).
        pred_cases: same shape, produced by the extractor/trained model.

    Returns:
        ``{"count", "cases", "micro", "macro"}`` where ``micro`` pools all names
        (character-level uses concatenated text) and ``macro`` averages case
        metrics.  Cases present in gold but missing from predictions count as an
        empty prediction (recall 0), which is the safe failure mode.
    """
    predictions = {str(case.get("id", "")): case for case in pred_cases}
    rows: list[dict[str, Any]] = []
    gold_text_all: list[str] = []
    pred_text_all: list[str] = []
    gold_names_all: list[str] = []
    pred_names_all: list[str] = []
    char_precisions: list[float] = []
    char_recalls: list[float] = []
    char_f1s: list[float] = []
    entity_precisions: list[float] = []
    entity_recalls: list[float] = []
    entity_f1s: list[float] = []
    json_ok_count = 0
    json_total = 0

    for gold_case in gold_cases:
        case_id = str(gold_case.get("id", ""))
        pred_case = predictions.get(case_id, {})
        gold_names = _case_names(gold_case)
        pred_names = _case_names(pred_case)
        gold_text = _case_text(gold_case)
        pred_text = _case_text(pred_case)
        char_scores = char_level_prf1(gold_text, pred_text)
        entity_scores = entity_prf1(gold_names, pred_names)

        gold_text_all.append(gold_text)
        pred_text_all.append(pred_text)
        gold_names_all.extend(gold_names)
        pred_names_all.extend(pred_names)
        char_precisions.append(char_scores["precision"])
        char_recalls.append(char_scores["recall"])
        char_f1s.append(char_scores["f1"])
        entity_precisions.append(entity_scores["precision"])
        entity_recalls.append(entity_scores["recall"])
        entity_f1s.append(entity_scores["f1"])

        json_ok = pred_case.get("json_ok")
        if json_ok is not None:
            json_total += 1
            json_ok_count += 1 if json_ok else 0

        rows.append(
            {
                "id": case_id,
                "gold": gold_names,
                "pred": pred_names,
                "char": char_scores,
                "entity": entity_scores,
            }
        )

    if not gold_cases:
        micro_char = _prf1(0, 0, 0)
        micro_entity = _prf1(0, 0, 0)
    else:
        micro_char = char_level_prf1("".join(gold_text_all), "".join(pred_text_all))
        micro_entity = entity_prf1(gold_names_all, pred_names_all)

    macro = {
        "char": {
            "precision": round(statistics.fmean(char_precisions), 4),
            "recall": round(statistics.fmean(char_recalls), 4),
            "f1": round(statistics.fmean(char_f1s), 4),
        },
        "entity": {
            "precision": round(statistics.fmean(entity_precisions), 4),
            "recall": round(statistics.fmean(entity_recalls), 4),
            "f1": round(statistics.fmean(entity_f1s), 4),
        },
    }
    report: dict[str, Any] = {
        "count": len(gold_cases),
        "micro": {"char": micro_char, "entity": micro_entity},
        "macro": macro,
        "cases": rows,
    }
    if json_total:
        report["json_compliance_rate"] = round(json_ok_count / json_total, 4)
    return report


def compare_reports(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Return after-minus-before deltas for the F1/precision/recall metrics."""
    deltas: dict[str, Any] = {"char": {}, "entity": {}, "protocol": []}
    for view in ("char", "entity"):
        for metric in ("precision", "recall", "f1"):
            try:
                before_value = float(before.get("micro", {}).get(view, {}).get(metric, 0.0))
                after_value = float(after.get("micro", {}).get(view, {}).get(metric, 0.0))
            except (TypeError, ValueError):  # pragma: no cover - malformed report
                before_value = after_value = 0.0
            deltas[view][metric] = round(after_value - before_value, 4)
    deltas["before_count"] = int(before.get("count", 0) or 0)
    deltas["after_count"] = int(after.get("count", 0) or 0)
    deltas["protocol"] = [
        "同一份 gold 数据集、同一批预测格式，只切换模型（基座 vs QLoRA adapter）",
        "before/after 分别保存 predictions JSONL，评测脚本离线计算，指标可复现",
        "只有实际跑出的数字才写进报告；预期提升见 docs/training.md（标注为预期）",
    ]
    return deltas


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _read_cases(path: Path) -> list[dict[str, Any]]:
    """Read a JSON array or JSONL file of cases."""
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    if raw.startswith("["):
        payload = json.loads(raw)
        if not isinstance(payload, list):
            raise ValueError(f"expected a JSON array in {path}")
        return [case for case in payload if isinstance(case, dict)]
    cases: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if line.strip():
            case = json.loads(line)
            if isinstance(case, dict):
                cases.append(case)
    return cases


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        prog="python -m storycast.training.evaluate",
        description="角色识别评测：字符级 / 实体级 P-R-F1，支持 before/after 对比",
    )
    parser.add_argument("--gold", required=True, help="金标 JSON/JSONL：每行 {id, characters:[...]}")
    parser.add_argument("--pred", required=True, help="预测 JSON/JSONL：与 gold 同格式")
    parser.add_argument("--baseline", default="", help="可选：微调前的预测文件，输出 before/after 差值")
    parser.add_argument("--details", action="store_true", help="输出每个 case 的明细")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the evaluation CLI and print a JSON report."""
    args = parse_args(argv)
    try:
        gold_cases = _read_cases(Path(args.gold))
        pred_cases = _read_cases(Path(args.pred))
        report = evaluate_cases(gold_cases, pred_cases)
        if args.baseline:
            baseline = evaluate_cases(gold_cases, _read_cases(Path(args.baseline)))
            report["before_after"] = compare_reports(baseline, report)
            report["baseline"] = baseline
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1

    payload = {"ok": True, "gold": args.gold, "pred": args.pred, **report}
    if not args.details:
        payload.pop("cases", None)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    sys.exit(main())
