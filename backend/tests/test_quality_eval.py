"""Tests for the golden-set evaluation harness and its API endpoints.

Covers: 404 before the first report, a full offline ``provider=mock`` run, report
persistence (DB + ``eval_dir/latest.json``), dataset filtering, parameter
validation, and the deterministic rule scorer that backs dialogue faithfulness.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from storycast.config import Settings
from storycast.llm.registry import AutoProvider
from storycast.quality.evaluator import (
    GoldenDialogueCase,
    GoldenDialogueCharacter,
    load_golden_dialogue,
    load_golden_story,
    load_latest_report,
    run_evaluation,
    score_dialogue_reply,
)
from storycast.storage.db import Storage

STORY_METRICS = {
    "json_compliance_rate",
    "story_completion_rate",
    "keyword_coverage",
    "page_count_compliance",
    "character_consistency",
    "repetition_rate",
}
DIALOGUE_METRICS = {"dialogue_faithfulness_pass_rate", "dialogue_faithfulness_avg"}


@pytest.fixture()
def api(app, storage):
    with TestClient(app) as client:
        yield client


def _metrics_by_name(report: dict) -> dict[str, float]:
    return {metric["name"]: metric["value"] for metric in report["metrics"]}


def test_golden_datasets_meet_minimum_size() -> None:
    stories = load_golden_story()
    dialogues = load_golden_dialogue()
    assert len(stories) >= 5
    assert len(dialogues) >= 8
    assert all(case.page_count >= 3 for case in stories)
    assert all(case.keywords and case.characters for case in stories)
    assert all(case.evidence and case.persona_points for case in dialogues)


def test_eval_latest_404_before_first_run(api) -> None:
    response = api.get("/api/metrics/eval/latest")
    assert response.status_code == 404
    assert "评测" in response.json()["detail"]


def test_eval_run_with_mock_provider(api, settings: Settings) -> None:
    response = api.post("/api/metrics/eval/run", json={"dataset": "all", "provider": "mock"})
    assert response.status_code == 200, response.text
    report = response.json()

    assert report["run_id"].startswith("ev_")
    assert report["dataset"] == "all"
    assert report["provider"] == "storycast-mock-v1"
    assert report["created_at"].endswith("Z")

    values = _metrics_by_name(report)
    assert STORY_METRICS <= set(values)
    assert DIALOGUE_METRICS <= set(values)
    assert values["json_compliance_rate"] == 1.0
    assert values["story_completion_rate"] == 1.0
    assert values["page_count_compliance"] == 1.0
    assert values["character_consistency"] == 1.0
    assert values["repetition_rate"] == 0.0
    # 23/24 expected theme keywords — 云朵 is deliberately never produced by the
    # mock fixture, so coverage is a real measurement instead of a constant 1.
    assert values["keyword_coverage"] == 0.9583
    assert values["dialogue_faithfulness_pass_rate"] == 1.0

    kinds = {case["kind"] for case in report["cases"]}
    assert kinds == {"story", "dialogue"}
    assert len([case for case in report["cases"] if case["kind"] == "story"]) == 6
    assert len([case for case in report["cases"] if case["kind"] == "dialogue"]) == 8

    # report persisted to disk for the demo / offline dashboard
    latest_path = settings.eval_dir / "latest.json"
    assert latest_path.exists()
    on_disk = json.loads(latest_path.read_text(encoding="utf-8"))
    assert on_disk["run_id"] == report["run_id"]

    # and readable through the latest endpoint
    latest = api.get("/api/metrics/eval/latest")
    assert latest.status_code == 200
    assert latest.json()["run_id"] == report["run_id"]


def test_eval_run_story_dataset_only(api) -> None:
    response = api.post("/api/metrics/eval/run", json={"dataset": "story", "provider": "mock"})
    assert response.status_code == 200, response.text
    report = response.json()
    names = set(_metrics_by_name(report))
    assert names == STORY_METRICS
    assert {case["kind"] for case in report["cases"]} == {"story"}


def test_eval_run_rejects_unknown_dataset_and_provider(api) -> None:
    bad_dataset = api.post("/api/metrics/eval/run", json={"dataset": "nope"})
    assert bad_dataset.status_code == 400
    assert bad_dataset.json()["code"] == "validation_error"

    bad_provider = api.post("/api/metrics/eval/run", json={"dataset": "all", "provider": "gpt-fake"})
    assert bad_provider.status_code == 400
    assert bad_provider.json()["code"] == "validation_error"


def test_run_evaluation_persists_report(
    settings: Settings,
    storage: Storage,
    provider: AutoProvider,
) -> None:
    report = run_evaluation(settings=settings, storage=storage, provider=provider)
    assert storage.count("evals") == 1
    latest = load_latest_report(storage)
    assert latest is not None
    assert latest.run_id == report.run_id
    assert latest.provider == "storycast-mock-v1"
    assert latest.metrics and latest.cases


def test_score_dialogue_reply_discriminates() -> None:
    case = GoldenDialogueCase(
        id="dlg_test",
        character=GoldenDialogueCharacter(name="小兔子", personality="好奇、有点急性子"),
        question="你最喜欢什么？",
        background="小兔子喜欢金黄的枫叶，把小篮子装得满满的。",
        evidence=["金黄的枫叶", "小篮子"],
        persona_points=["好奇", "急性子"],
        forbidden=["冬天"],
    )

    good = score_dialogue_reply("哇！金黄的枫叶真好看，我要好奇又急性子地把它放进小篮子。", case)
    assert good["score"] == 1.0
    assert good["passed"] is True
    assert good["verdict"] == "faithful"

    partial = score_dialogue_reply("我喜欢金黄的枫叶。", case)
    assert partial["score"] == 0.25
    assert partial["passed"] is False
    assert partial["missing_evidence"] == ["小篮子"]
    assert partial["missing_persona"] == ["好奇", "急性子"]

    off_character = score_dialogue_reply("冬天到了，我要去雪人那里。", case)
    assert off_character["passed"] is False
    assert off_character["verdict"] == "off_character"
    assert off_character["forbidden_hits"] == ["冬天"]

    capped = score_dialogue_reply("金黄的枫叶和小篮子，我很好奇也很急性子，冬天也不怕！", case)
    assert capped["score"] == 0.5  # forbidden term caps the score
    assert capped["passed"] is False
