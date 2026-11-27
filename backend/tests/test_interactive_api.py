"""API contract tests for interactive pages: generate / list / preview / edit / insert.

Every test runs against the real app with an isolated SQLite file and the offline
mock provider (see ``tests/conftest.py``), so the suite is fully offline.
"""

from __future__ import annotations

import pytest

import storycast.interactive.mock  # noqa: F401  (registers the interactive_page fixture)
from storycast.llm.mock import JSON_HANDLERS

CORE_KINDS = ("tap", "drag", "quiz", "sort", "reveal")

PAGE_ROWS = (
    {
        "index_no": 1,
        "title": "秋天的第一片叶子",
        "text": "小兔子跳进树林，捡起一片金黄的枫叶。",
        "character_names": ["小兔子", "小松鼠"],
        "interaction_hint": "点击枫叶，叶子会飘落",
    },
    {
        "index_no": 2,
        "title": "风儿轻轻吹",
        "text": "风儿轻轻吹，叶子飘呀飘。",
        "character_names": ["小兔子"],
        "interaction_hint": "拖一拖落叶",
    },
)


@pytest.fixture()
def pages(client, book) -> list[dict]:
    """Two picture-book pages created directly through the app's storage."""
    storage = client.app.state.storage
    created = []
    for row in PAGE_ROWS:
        created.append(storage.insert("pages", {"book_id": book["id"], **row}))
    return created


def _generate(client, book, **payload) -> dict:
    response = client.post(f"/api/books/{book['id']}/interactive/generate", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------------------
# generation + preview
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", CORE_KINDS)
def test_generate_each_core_kind_and_preview_sandbox_document(client, book, pages, kind):
    body = _generate(client, book, page_id=pages[0]["id"], kind=kind, requirement="课堂投屏用")
    assert body["id"].startswith("ip_")
    assert body["book_id"] == book["id"]
    assert body["page_id"] == pages[0]["id"]
    assert body["page_index"] == 1
    assert body["kind"] == kind
    assert body["status"] == "draft"
    assert body["provider"] == "mock"
    assert body["degraded"] is False
    assert body["title"] and body["description"]
    assert body["html"] and body["css"] and body["js"]
    assert body["created_at"] and body["updated_at"]

    preview = client.get(f"/api/interactive/{body['id']}/preview")
    assert preview.status_code == 200
    payload = preview.json()
    assert payload["id"] == body["id"]
    assert payload["sandbox"] == "allow-scripts"
    assert payload["document"].startswith("<!DOCTYPE html>")
    assert payload["bytes"] == len(payload["document"].encode("utf-8"))
    lowered = payload["document"].lower()
    assert "http://" not in lowered
    assert "https://" not in lowered
    assert "<script src" not in lowered
    assert "fetch(" not in lowered


def test_generate_paint_kind_is_supported_by_the_shared_schema(client, book, pages):
    body = _generate(client, book, page_id=pages[0]["id"], kind="paint")
    assert body["kind"] == "paint"
    preview = client.get(f"/api/interactive/{body['id']}/preview").json()
    assert "paint-canvas" in preview["document"]


def test_generate_without_page_id_yields_unbound_interactive(client, book):
    body = _generate(client, book, kind="tap", title="整本书的互动页")
    assert body["page_id"] == ""
    assert body["page_index"] == 0
    assert body["title"]


# ---------------------------------------------------------------------------
# list / detail / book detail
# ---------------------------------------------------------------------------


def test_list_detail_and_book_detail_expose_page_index(client, book, pages):
    first = _generate(client, book, page_id=pages[0]["id"], kind="tap")
    second = _generate(client, book, kind="quiz")

    listing = client.get(f"/api/books/{book['id']}/interactive")
    assert listing.status_code == 200
    items = listing.json()
    assert {item["id"] for item in items} == {first["id"], second["id"]}
    assert all("provider" in item and "degraded" in item for item in items)

    detail = client.get(f"/api/interactive/{first['id']}").json()
    assert detail["title"] == first["title"]
    assert detail["html"] == first["html"]
    assert detail["page_index"] == 1

    book_detail = client.get(f"/api/books/{book['id']}").json()
    assert len(book_detail["interactive_pages"]) == 2
    matched = [item for item in book_detail["interactive_pages"] if item["id"] == first["id"]]
    assert matched and matched[0]["page_index"] == 1


# ---------------------------------------------------------------------------
# teacher edits / approval
# ---------------------------------------------------------------------------


def test_put_edit_approve_sanitizes_and_records_metric(client, book, pages):
    created = _generate(client, book, page_id=pages[0]["id"], kind="quiz")
    dirty_html = (
        '<p>老师改过的正文</p>'
        '<a href="https://evil.example/page">链接</a>'
        '<script src="https://evil.example/x.js"></script>'
    )
    response = client.put(
        f"/api/interactive/{created['id']}",
        json={"title": "老师改过的标题", "status": "approved", "html": dirty_html},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "老师改过的标题"
    assert body["status"] == "approved"
    assert "改过的正文" in body["html"]
    assert "https://" not in body["html"]
    assert "<script src" not in body["html"]

    preview = client.get(f"/api/interactive/{created['id']}/preview").json()
    assert "https://" not in preview["document"]

    storage = client.app.state.storage
    assert storage.count("metric_events", {"name": "interactive.approved"}) >= 1
    approved_events = storage.find("metric_events", {"name": "interactive.approved"})
    assert approved_events[-1]["book_id"] == book["id"]


# ---------------------------------------------------------------------------
# insert into a picture-book page
# ---------------------------------------------------------------------------


def test_insert_binds_page_and_returns_correct_page_index(client, book, pages):
    created = _generate(client, book, kind="reveal")
    assert created["page_id"] == "" and created["page_index"] == 0

    response = client.post(f"/api/interactive/{created['id']}/insert", json={"page_id": pages[1]["id"]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["page_id"] == pages[1]["id"]
    assert body["page_index"] == 2

    listing = client.get(f"/api/books/{book['id']}/interactive").json()
    assert listing[0]["id"] == created["id"]
    assert listing[0]["page_index"] == 2

    storage = client.app.state.storage
    assert storage.count("metric_events", {"name": "interactive.inserted"}) >= 1
    inserted = storage.find("metric_events", {"name": "interactive.inserted"})
    labels = inserted[-1]["labels_json"]
    assert labels["page_id"] == pages[1]["id"]
    assert labels["page_index"] == 2

    assert client.post(f"/api/interactive/{created['id']}/insert", json={"page_id": "pg_missing"}).status_code == 404


# ---------------------------------------------------------------------------
# errors: 404s and cross-book page ids
# ---------------------------------------------------------------------------


def test_missing_resources_return_404(client, book):
    assert client.post("/api/books/bk_missing/interactive/generate", json={"kind": "tap"}).status_code == 404
    assert (
        client.post(
            f"/api/books/{book['id']}/interactive/generate",
            json={"page_id": "pg_missing", "kind": "tap"},
        ).status_code
        == 404
    )
    assert client.get("/api/books/bk_missing/interactive").status_code == 404
    assert client.get("/api/interactive/ip_missing").status_code == 404
    assert client.put("/api/interactive/ip_missing", json={"title": "x"}).status_code == 404
    assert client.get("/api/interactive/ip_missing/preview").status_code == 404
    assert client.post("/api/interactive/ip_missing/insert", json={"page_id": "pg_missing"}).status_code == 404


def test_page_from_another_book_is_rejected(client, book):
    storage = client.app.state.storage
    foreign = storage.insert(
        "pages",
        {"book_id": "bk_other_book", "index_no": 1, "title": "别的绘本", "text": "别的内容。"},
    )
    response = client.post(
        f"/api/books/{book['id']}/interactive/generate",
        json={"page_id": foreign["id"], "kind": "tap"},
    )
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# degradation, metrics and traces
# ---------------------------------------------------------------------------


def test_dirty_mock_output_degrades_with_provider_fields(client, book, pages, monkeypatch):
    dirty = {
        "title": "外链页面",
        "description": "bad",
        "html": '<div>坏内容</div><script src="https://evil.example/x.js"></script>',
        "css": "@import url(https://evil.example/a.css);",
        "js": 'fetch("https://evil.example/api");',
    }
    monkeypatch.setitem(JSON_HANDLERS, "interactive_page", lambda _context: dirty)

    body = _generate(client, book, page_id=pages[0]["id"], kind="tap")
    assert body["provider"] == "template"
    assert body["degraded"] is True
    assert body["html"]

    preview = client.get(f"/api/interactive/{body['id']}/preview").json()
    document = preview["document"]
    assert document.startswith("<!DOCTYPE html>")
    assert "https://" not in document.lower()
    assert "fetch(" not in document
    assert '<button class="actor"' in document


def test_pipeline_writes_generated_metric_and_traces(client, book, pages):
    created = _generate(client, book, page_id=pages[0]["id"], kind="drag")
    storage = client.app.state.storage

    generated = storage.find("metric_events", {"name": "interactive.generated"})
    assert generated
    labels = generated[-1]["labels_json"]
    assert labels["kind"] == "drag"
    assert labels["provider"] == "mock"
    assert labels["degraded"] is False

    traces = storage.find("traces", {"kind": "interactive"})
    names = {trace["name"] for trace in traces}
    assert "interactive.generate" in names
    generate_trace = next(trace for trace in traces if trace["name"] == "interactive.generate")
    assert generate_trace["status"] == "ok"
    assert generate_trace["provider"]
    assert generate_trace["payload_json"]["interactive_id"] == created["id"]

    client.get(f"/api/interactive/{created['id']}/preview")
    client.get(f"/api/interactive/{created['id']}")
    assert {"interactive.preview", "interactive.get"} <= {trace["name"] for trace in storage.find("traces", {"kind": "interactive"})}


def test_failed_lookup_is_traced_as_error(client):
    assert client.get("/api/interactive/ip_missing").status_code == 404
    storage = client.app.state.storage
    traces = storage.find("traces", {"kind": "interactive"})
    assert any(trace["name"] == "interactive.get" and trace["status"] == "error" for trace in traces)
