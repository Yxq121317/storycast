"""Pytest fixtures: an isolated app per test (temporary SQLite + asset dirs + mock providers).

The fixtures intentionally go through the real ``create_app`` lifespan so route
modules, mock-fixture registration and storage wiring are exercised exactly like in
production.  Every test gets its own database, so tests can run in any order and in
parallel workers.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from storycast.config import Settings, get_settings, reset_settings_cache
from storycast.llm.registry import get_provider
from storycast.quality.tracer import reset_tracer
from storycast.storage.db import get_storage, reset_storage
from storycast.storage.files import reset_file_store


@pytest.fixture()
def settings(tmp_path) -> Settings:
    base = get_settings()
    data_dir = tmp_path / "data"
    settings = base.with_overrides(
        data_dir=data_dir,
        db_path=data_dir / "storycast.db",
        asset_dir=data_dir / "assets",
        image_cache_dir=data_dir / "image_cache",
        trace_dir=data_dir / "traces",
        eval_dir=data_dir / "evals",
        llm_mode="mock",
        image_mode="mock",
        embedding_mode="mock",
        langfuse_enabled=False,
    )
    settings.ensure_dirs()
    return settings


@pytest.fixture()
def storage(settings: Settings):
    reset_storage()
    reset_file_store()
    reset_tracer()
    storage = get_storage(settings)
    yield storage
    storage.close()


@pytest.fixture()
def provider(settings: Settings):
    return get_provider(settings)


@pytest.fixture()
def app(settings: Settings):
    from storycast.api.app import create_app

    reset_storage()
    reset_file_store()
    reset_tracer()
    application = create_app(settings)
    yield application
    reset_storage()
    reset_file_store()
    reset_tracer()


@pytest.fixture()
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _clean_caches():
    """Keep process-wide singletons from leaking between tests."""
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture()
def course(client) -> dict:
    response = client.post(
        "/api/courses",
        json={
            "title": "测试课程·小种子",
            "subject": "科学",
            "grade": "中班",
            "theme": "种子发芽",
            "summary": "一颗小种子在春天发芽的故事。",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture()
def book(client, course) -> dict:
    response = client.post(
        f"/api/courses/{course['id']}/books",
        json={"title": "小种子的春天", "style": "温暖水彩", "page_count": 6},
    )
    assert response.status_code == 201, response.text
    return response.json()
