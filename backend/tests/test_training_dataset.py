"""Tests for the LoRA dataset builder and the training routes.

Covers the acceptance criteria: ``POST /training/dataset`` produces a valid
``messages`` JSONL with long-tail cases, the report is persisted/readable, real
database characters are used when present, and bad parameters are rejected.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from storycast.config import Settings
from storycast.storage.db import Storage
from storycast.training.data import LONG_TAIL_KINDS, build_dataset, load_cases, load_latest_report


@pytest.fixture()
def api(app, storage):
    with TestClient(app) as client:
        yield client


def _seed_book(storage: Storage) -> str:
    book = storage.insert(
        "books",
        {
            "course_id": "cr_seed",
            "title": "秋天的颜色·测试绘本",
            "style": "温暖水彩",
            "page_count": 2,
            "status": "ready",
            "synopsis": "小兔子在树林里寻找秋天的颜色。",
        },
    )
    for name, role, relations in (
        ("小兔子", "主角", []),
        ("兔妈妈", "配角", [{"name": "小兔子", "relation": "妈妈"}]),
    ):
        storage.insert(
            "characters",
            {
                "book_id": book["id"],
                "name": name,
                "role": role,
                "prompt_status": "confirmed",
                "relations": relations,
                "color_palette": ["#F5E6D3"],
            },
        )
    for index, text in enumerate(
        ("小兔子跳进树林，抬头看见金黄的枫叶。", "兔妈妈提着篮子走过来，和小兔子一起捡落叶。"),
        start=1,
    ):
        storage.insert(
            "pages",
            {
                "book_id": book["id"],
                "index_no": index,
                "title": f"第{index}页",
                "text": text,
                "character_names": ["小兔子", "兔妈妈"],
            },
        )
    return str(book["id"])


def test_latest_report_404_before_build(api) -> None:
    response = api.get("/api/training/dataset")
    assert response.status_code == 404
    assert "数据集" in response.json()["detail"]


def test_post_dataset_builds_valid_jsonl_with_long_tail(api, settings: Settings) -> None:
    response = api.post("/api/training/dataset")
    assert response.status_code == 200, response.text
    report = response.json()

    assert report["cases"] > 0
    assert report["long_tail_cases"] >= 4
    assert report["long_tail_cases"] == 12  # 3 fallback books × 4 augmentation kinds
    assert "主角" in report["labels"]
    assert report["notes"], "report must explain where the samples came from"

    dataset_path = Path(report["path"])
    assert dataset_path.exists()
    resolved = dataset_path.resolve()
    assert resolved.is_relative_to(Path(settings.data_dir).resolve())

    lines = [line for line in dataset_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == report["cases"] == 15

    long_tail_kinds: set[str] = set()
    base_cases = 0
    for line in lines:
        case = json.loads(line)
        assert case["id"].startswith("lora_")
        messages = case["messages"]
        assert [message["role"] for message in messages] == ["system", "user", "assistant"]
        label = json.loads(messages[2]["content"])
        assert isinstance(label["characters"], list) and label["characters"]
        assert "long_tail" in label
        if case["meta"]["long_tail"]:
            long_tail_kinds.add(case["meta"]["long_tail"])
        else:
            base_cases += 1
    assert base_cases == 3
    assert long_tail_kinds == set(LONG_TAIL_KINDS)

    # GET returns the persisted latest report
    latest = api.get("/api/training/dataset")
    assert latest.status_code == 200
    assert latest.json()["path"] == report["path"]
    assert latest.json()["cases"] == report["cases"]


def test_post_dataset_uses_confirmed_characters_from_database(api, storage: Storage) -> None:
    book_id = _seed_book(storage)
    response = api.post("/api/training/dataset", json={"book_id": book_id})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["cases"] == 5  # one base case + four long-tail cases
    assert report["long_tail_cases"] == 4
    assert any("数据库" in note for note in report["notes"])

    cases = load_cases(report["path"])
    assert len(cases) == 5
    base_case = next(case for case in cases if case["meta"]["long_tail"] is None)
    labels = json.loads(base_case["messages"][2]["content"])
    assert {item["name"] for item in labels["characters"]} == {"小兔子", "兔妈妈"}
    assert any(case["meta"]["long_tail"] == "missing_character" for case in cases)
    assert any(case["meta"]["long_tail"] == "merged_characters" for case in cases)
    assert any(case["meta"]["long_tail"] == "alias_confusion" for case in cases)
    assert any(case["meta"]["long_tail"] == "relation_confusion" for case in cases)


def test_post_dataset_unknown_book_404(api) -> None:
    response = api.post("/api/training/dataset", json={"book_id": "bk_missing"})
    assert response.status_code == 404


def test_post_dataset_rejects_output_outside_data_dir(api, settings: Settings) -> None:
    outside = str(Path(settings.data_dir).parent / "outside.jsonl")
    response = api.post("/api/training/dataset", json={"output_path": outside})
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "validation_error"


def test_custom_output_path_inside_data_dir(api, settings: Settings) -> None:
    response = api.post("/api/training/dataset", json={"output_path": "training/custom.jsonl"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert Path(report["path"]).name == "custom.jsonl"
    assert Path(report["path"]).resolve().is_relative_to(Path(settings.data_dir).resolve())
    assert load_latest_report(settings) is not None


def test_build_dataset_falls_back_when_database_empty(settings: Settings, storage: Storage) -> None:
    report = build_dataset(settings, storage)
    assert report.cases == 15
    assert report.long_tail_cases == 12
    assert any("回退" in note for note in report.notes)


def test_load_cases_rejects_malformed_jsonl(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "x", "messages": [{"role": "user", "content": "hi"}]}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_cases(bad)
