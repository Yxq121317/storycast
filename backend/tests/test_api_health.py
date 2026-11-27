"""Health endpoint + seeded data contract tests."""

from __future__ import annotations


def test_health_reports_mock_providers(client):
    response = client.get("/api/health")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["llm"]["mode"] == "mock"
    assert payload["llm"]["name"] == "mock"
    assert payload["offline"] is True
    assert payload["db_path"].endswith("storycast.db")
    assert payload["checks"]["db"] == "ok"


def test_seed_courses_are_idempotent(client, storage):
    first = client.get("/api/courses").json()
    assert len(first) >= 5
    # Re-running the seeder must not duplicate the bundled library.
    from storycast.seed import ensure_seed_courses

    assert ensure_seed_courses(storage) == 0
    assert len(client.get("/api/courses").json()) == len(first)
    titles = {course["title"] for course in first}
    assert "秋天的颜色" in titles
