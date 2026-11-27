"""Tests for the quality-dashboard metric aggregation and the traces endpoint.

Covers the acceptance criteria: an empty database returns all-zero metrics, a
seeded synthetic data loop produces the expected numbers, and the traces API
filters/validates parameters.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from storycast.config import Settings
from storycast.quality.metrics import compute_overview, recent_degraded
from storycast.storage.db import Storage


@pytest.fixture()
def api(app, storage):
    """Test client sharing the ``storage`` fixture connection (one temp database)."""
    with TestClient(app) as client:
        yield client


def _run(storage: Storage, *, status: str, started: str, finished: str) -> None:
    storage.insert(
        "generation_runs",
        {
            "book_id": "bk_metrics",
            "kind": "story",
            "status": status,
            "provider": "mock",
            "degraded": False,
            "started_at": started,
            "finished_at": finished,
            "meta_json": {"pages": 8},
        },
    )


def _trace(
    storage: Storage,
    *,
    trace_id: str,
    name: str,
    kind: str = "story",
    status: str = "ok",
    latency_ms: int = 0,
    degraded: bool = False,
    created_at: str = "2026-11-25T06:00:00Z",
) -> None:
    storage.insert(
        "traces",
        {
            "trace_id": trace_id,
            "name": name,
            "kind": kind,
            "status": status,
            "book_id": "bk_metrics",
            "latency_ms": latency_ms,
            "provider": "mock",
            "degraded": degraded,
            "payload_json": {},
            "created_at": created_at,
        },
    )


def _seed_synthetic_loop(storage: Storage) -> None:
    """Insert a small but complete data loop with known expected metrics."""
    # --- story runs: 4 runs, 3 completed, latencies 6s / 8s / 10s -----------
    _run(storage, status="succeeded", started="2026-11-25T06:00:00Z", finished="2026-11-25T06:00:06Z")
    _run(storage, status="succeeded", started="2026-11-25T06:01:00Z", finished="2026-11-25T06:01:08Z")
    _run(storage, status="succeeded", started="2026-11-25T06:02:00Z", finished="2026-11-25T06:02:10Z")
    _run(storage, status="failed", started="2026-11-25T06:03:00Z", finished="")

    # --- pages: 8 total, 4 approved ----------------------------------------
    for index in range(1, 9):
        storage.insert(
            "pages",
            {
                "book_id": "bk_metrics",
                "index_no": index,
                "title": f"第{index}页",
                "text": f"第{index}页的故事正文",
                "status": "approved" if index <= 4 else "pending",
            },
        )

    # --- versions / edits: 2 rewrite + 1 continue + manual edit on 2 pages --
    storage.insert(
        "page_versions",
        {"book_id": "bk_metrics", "page_id": "pg_1", "version": 2, "source": "rewrite", "text": "改写稿"},
    )
    storage.insert(
        "page_versions",
        {"book_id": "bk_metrics", "page_id": "pg_2", "version": 2, "source": "rewrite", "text": "改写稿"},
    )
    storage.insert(
        "page_versions",
        {"book_id": "bk_metrics", "page_id": "pg_3", "version": 2, "source": "continue", "text": "续写页"},
    )
    storage.insert(
        "page_versions",
        {"book_id": "bk_metrics", "page_id": "pg_4", "version": 2, "source": "manual", "text": "教师修改"},
    )
    storage.insert(
        "edits",
        {
            "book_id": "bk_metrics",
            "target_type": "page",
            "target_id": "pg_5",
            "field": "text",
            "before_text": "旧",
            "after_text": "新",
        },
    )

    # --- dialogue: 2 sessions, 4 messages, 3 character messages -------------
    for session_id in ("ds_1", "ds_2"):
        storage.insert("dialogue_sessions", {"book_id": "bk_metrics", "character_id": "ch_1", "title": "聊天"})
    storage.insert(
        "dialogue_messages",
        {
            "session_id": "ds_1",
            "book_id": "bk_metrics",
            "role": "character",
            "content": "我最喜欢金黄的枫叶！",
            "faithfulness_json": {"score": 0.9, "verdict": "faithful", "checks": []},
            "latency_ms": 800,
            "provider": "mock",
        },
    )
    storage.insert(
        "dialogue_messages",
        {
            "session_id": "ds_1",
            "book_id": "bk_metrics",
            "role": "character",
            "content": "我要去月亮上！",
            "faithfulness_json": {"score": 0.8, "verdict": "off_character", "checks": []},
            "latency_ms": 900,
            "provider": "mock",
        },
    )
    storage.insert(
        "dialogue_messages",
        {
            "session_id": "ds_2",
            "book_id": "bk_metrics",
            "role": "character",
            "content": "小种子发芽啦。",
            "faithfulness_json": {
                "score": 0.6,
                "verdict": "minor_drift",
                "checks": [{"name": "人设一致", "passed": False}],
            },
            "latency_ms": 1000,
            "provider": "mock",
        },
    )
    storage.insert(
        "dialogue_messages",
        {"session_id": "ds_2", "book_id": "bk_metrics", "role": "user", "content": "你好呀", "latency_ms": 0},
    )

    # --- characters / assets: 3 characters, 3 images, 2 cutouts -------------
    for index in range(1, 4):
        storage.insert("characters", {"book_id": "bk_metrics", "name": f"角色{index}", "role": "配角"})
    for index in range(1, 4):
        storage.insert(
            "assets",
            {
                "book_id": "bk_metrics",
                "owner_type": "character",
                "owner_id": f"ch_{index}",
                "kind": "character_image",
            },
        )
    for index in range(1, 3):
        storage.insert(
            "assets",
            {
                "book_id": "bk_metrics",
                "owner_type": "character",
                "owner_id": f"ch_{index}",
                "kind": "cutout",
                "transparent": True,
            },
        )

    # --- interactive pages: 2 generated, 1 approved, 1 inserted ------------
    storage.insert(
        "interactive_pages",
        {"book_id": "bk_metrics", "title": "点一点", "kind": "tap", "status": "approved", "page_id": "pg_1"},
    )
    storage.insert(
        "interactive_pages",
        {"book_id": "bk_metrics", "title": "拖一拖", "kind": "drag", "status": "draft", "page_id": ""},
    )

    # --- traces: one image failure, one interactive failure, one degraded ---
    _trace(storage, trace_id="tr_image_error", name="character.image", kind="character", status="error", latency_ms=7000)
    _trace(storage, trace_id="tr_image_ok", name="character.image", kind="character", status="ok", latency_ms=5000)
    _trace(
        storage,
        trace_id="tr_interactive_error",
        name="interactive.generate",
        kind="interactive",
        status="error",
        latency_ms=100,
    )
    _trace(
        storage,
        trace_id="tr_story_degraded",
        name="story.generate",
        kind="story",
        status="ok",
        latency_ms=9000,
        degraded=True,
        created_at="2026-11-25T06:05:00Z",
    )


def test_empty_database_returns_zero_overview(api) -> None:
    response = api.get("/api/metrics/overview")
    assert response.status_code == 200, response.text
    data = response.json()
    for group in ("story", "dialogue", "assets", "interactive"):
        for key, value in data[group].items():
            assert value in (0, 0.0), f"{group}.{key} should be zero on an empty DB, got {value!r}"
    assert data["degraded"] is False
    assert data["provider"]
    assert data["generated_at"].endswith("Z")


def test_overview_aggregates_synthetic_loop(api, storage) -> None:
    _seed_synthetic_loop(storage)
    response = api.get("/api/metrics/overview")
    assert response.status_code == 200, response.text
    data = response.json()

    story = data["story"]
    assert story["runs"] == 4
    assert story["completed"] == 3
    assert story["completion_rate"] == 0.75
    assert story["avg_latency_ms"] == 8000
    assert story["pages_generated"] == 8
    assert story["page_review_rate"] == 0.5
    assert story["edit_rate"] == 0.25
    assert story["rewrite_count"] == 2
    assert story["continue_count"] == 1

    dialogue = data["dialogue"]
    assert dialogue["sessions"] == 2
    assert dialogue["messages"] == 4
    assert dialogue["completion_rate"] == 1.0
    assert dialogue["faithfulness_avg"] == 0.7667
    # message #2 is verdict=off_character and message #3 has a failed 「人设一致」 check
    assert dialogue["off_character_rate"] == 0.6667
    assert dialogue["avg_latency_ms"] == 900

    assets = data["assets"]
    assert assets["characters"] == 3
    assert assets["image_generated"] == 3
    assert assets["image_success_rate"] == 0.75
    assert assets["cutout_count"] == 2
    assert assets["cutout_success_rate"] == 1.0
    assert assets["avg_generation_ms"] == 6000

    interactive = data["interactive"]
    assert interactive["generated"] == 2
    assert interactive["approved"] == 1
    assert interactive["inserted"] == 1
    assert interactive["generation_success_rate"] == 0.6667

    assert data["degraded"] is True
    assert data["provider"] == "storycast-mock-v1"


def test_compute_overview_is_pure_and_accepts_forced_degraded(settings: Settings, storage: Storage) -> None:
    overview = compute_overview(storage, settings, provider="forced", degraded=False)
    assert overview.provider == "forced"
    assert overview.degraded is False
    assert recent_degraded(storage) is False


def test_traces_endpoint_filters_and_orders(api, storage) -> None:
    _trace(storage, trace_id="tr_old", name="story.generate", kind="story", created_at="2026-11-25T06:00:01Z")
    _trace(storage, trace_id="tr_new", name="dialogue.chat", kind="dialogue", created_at="2026-11-25T06:00:02Z")

    response = api.get("/api/metrics/traces")
    assert response.status_code == 200, response.text
    rows = response.json()
    assert [row["trace_id"] for row in rows] == ["tr_new", "tr_old"]
    assert rows[0]["kind"] == "dialogue"

    filtered = api.get("/api/metrics/traces", params={"kind": "story"}).json()
    assert [row["trace_id"] for row in filtered] == ["tr_old"]

    limited = api.get("/api/metrics/traces", params={"limit": 1}).json()
    assert len(limited) == 1


def test_traces_endpoint_validates_parameters(api) -> None:
    bad_kind = api.get("/api/metrics/traces", params={"kind": "unknown"})
    assert bad_kind.status_code == 400, bad_kind.text
    assert bad_kind.json()["code"] == "validation_error"

    assert api.get("/api/metrics/traces", params={"limit": 0}).status_code == 422
    assert api.get("/api/metrics/traces", params={"limit": 501}).status_code == 422


def test_metric_sources_documented_for_every_metric_group() -> None:
    from storycast.quality.metrics import METRIC_SOURCES

    for prefix in ("story.", "dialogue.", "assets.", "interactive."):
        assert any(key.startswith(prefix) for key in METRIC_SOURCES)
