"""Tests for the character-recognition evaluation utilities (char/entity P-R-F1).

Also exercises the before/after comparison protocol and the CLI entry point on
small deterministic fixtures; no model, network or GPU is involved.
"""

from __future__ import annotations

import json
from pathlib import Path

from storycast.training.evaluate import (
    char_level_prf1,
    compare_reports,
    entity_prf1,
    evaluate_cases,
    main,
    normalize_text,
)


def test_normalize_text_strips_punctuation_and_whitespace() -> None:
    assert normalize_text(" 小兔子、兔妈妈！ ") == "小兔子兔妈妈"
    assert normalize_text("Rabbit, Bunny.") == "rabbitbunny"


def test_char_level_prf1_partial_name() -> None:
    scores = char_level_prf1("小兔子、兔妈妈", "小兔子")
    assert scores["precision"] == 1.0
    assert scores["recall"] == 0.5
    assert scores["f1"] == 0.6667

    partial = char_level_prf1("小兔子", "小兔")
    assert partial["precision"] == 1.0
    assert partial["recall"] == 0.6667
    assert partial["f1"] == 0.8


def test_char_level_prf1_empty_conventions() -> None:
    assert char_level_prf1("", "") == {"precision": 1.0, "recall": 1.0, "f1": 1.0, "matched": 0.0}
    one_sided = char_level_prf1("小兔子", "")
    assert one_sided["precision"] == 0.0
    assert one_sided["recall"] == 0.0
    assert one_sided["f1"] == 0.0


def test_entity_prf1_strict_set_overlap() -> None:
    scores = entity_prf1(["小兔子", "兔妈妈"], ["小兔子", " 小兔子 "])
    assert scores["precision"] == 1.0
    assert scores["recall"] == 0.5
    assert scores["f1"] == 0.6667

    extra = entity_prf1(["小熊"], ["小熊", "牙医"])
    assert extra["precision"] == 0.5
    assert extra["recall"] == 1.0
    assert extra["f1"] == 0.6667


def test_evaluate_cases_micro_and_macro() -> None:
    gold = [
        {"id": "c1", "characters": ["小兔子", "兔妈妈"]},
        {"id": "c2", "characters": ["小熊"]},
    ]
    pred = [
        {"id": "c1", "characters": ["小兔子"]},
        {"id": "c2", "characters": ["小熊", "牙医"], "json_ok": True},
    ]
    report = evaluate_cases(gold, pred)
    assert report["count"] == 2
    assert report["micro"]["entity"] == {
        "precision": 0.6667,
        "recall": 0.6667,
        "f1": 0.6667,
        "matched": 2.0,
    }
    assert report["json_compliance_rate"] == 1.0
    assert report["macro"]["entity"]["f1"] > 0.0
    assert len(report["cases"]) == 2

    # missing prediction counts as an empty prediction (recall 0), not a crash
    missing = evaluate_cases(gold, [pred[0]])
    assert missing["count"] == 2
    assert missing["cases"][1]["pred"] == []
    assert missing["cases"][1]["entity"]["recall"] == 0.0


def test_compare_reports_deltas() -> None:
    before = evaluate_cases([{"id": "c1", "characters": ["小兔子", "兔妈妈"]}], [{"id": "c1", "characters": []}])
    after = evaluate_cases(
        [{"id": "c1", "characters": ["小兔子", "兔妈妈"]}],
        [{"id": "c1", "characters": ["小兔子", "兔妈妈"]}],
    )
    deltas = compare_reports(before, after)
    assert deltas["entity"]["f1"] == 1.0
    assert deltas["char"]["recall"] == 1.0
    assert deltas["before_count"] == 1
    assert deltas["protocol"]


def test_cli_writes_json_report(tmp_path: Path, capsys) -> None:
    gold_path = tmp_path / "gold.jsonl"
    pred_path = tmp_path / "pred.jsonl"
    gold_path.write_text(
        "\n".join(
            [
                json.dumps({"id": "c1", "characters": ["小兔子", "兔妈妈"]}, ensure_ascii=False),
                json.dumps({"id": "c2", "characters": ["小熊"]}, ensure_ascii=False),
            ]
        ),
        encoding="utf-8",
    )
    pred_path.write_text(
        json.dumps({"id": "c1", "characters": ["小兔子"]}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    assert main(["--gold", str(gold_path), "--pred", str(pred_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["count"] == 2
    assert payload["micro"]["entity"]["recall"] == 0.3333


def test_cli_missing_file_returns_error(tmp_path: Path, capsys) -> None:
    assert main(["--gold", str(tmp_path / "missing.json"), "--pred", str(tmp_path / "missing.json")]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]


def test_before_after_cli_protocol(tmp_path: Path, capsys) -> None:
    gold_path = tmp_path / "gold.jsonl"
    gold_path.write_text(
        json.dumps({"id": "c1", "characters": ["小兔子", "兔妈妈"]}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    baseline_path = tmp_path / "before.jsonl"
    baseline_path.write_text(json.dumps({"id": "c1", "characters": []}) + "\n", encoding="utf-8")
    after_path = tmp_path / "after.jsonl"
    after_path.write_text(
        json.dumps({"id": "c1", "characters": ["小兔子", "兔妈妈"]}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--gold",
                str(gold_path),
                "--pred",
                str(after_path),
                "--baseline",
                str(baseline_path),
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["before_after"]["entity"]["f1"] == 1.0
    assert payload["before_after"]["after_count"] == 1
