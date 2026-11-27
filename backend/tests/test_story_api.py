"""Story generation API contract tests: SSE pipeline, page edits, rewrite, continue, rollback.

Everything runs against the offline Mock provider (the ``settings`` fixture forces
``llm_mode=mock``), so the suite is deterministic and network-free.
"""

from __future__ import annotations

import json


# --- helpers -----------------------------------------------------------------


def parse_sse(body: str) -> list[tuple[str, dict]]:
    """Parse a recorded ``text/event-stream`` body into ``(event, data)`` pairs."""
    events: list[tuple[str, dict]] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        event = ""
        data: dict = {}
        for line in lines:
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                raw = line.split(":", 1)[1].strip()
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:  # pragma: no cover - defensive
                    data = {"raw": raw}
        if event:
            events.append((event, data))
    return events


def generate(client, book_id: str, **payload) -> list[tuple[str, dict]]:
    """POST the SSE generate endpoint and return the parsed event list."""
    response = client.post(f"/api/books/{book_id}/generate", json=payload)
    assert response.status_code == 200, response.text
    assert "text/event-stream" in response.headers["content-type"]
    return parse_sse(response.text)


def book_pages(client, book_id: str) -> list[dict]:
    return client.get(f"/api/books/{book_id}").json()["pages"]


def names(events: list[tuple[str, dict]]) -> list[str]:
    return [event for event, _ in events]


# --- full generation ---------------------------------------------------------


def test_generate_stream_builds_whole_book(client, book, storage):
    page_count = 6
    events = generate(client, book["id"], page_count=page_count)
    event_names = names(events)

    # contract ordering: run_started -> outline_ready -> ... -> book_ready -> done
    assert event_names[0] == "run_started"
    assert event_names[1] == "outline_ready"
    assert event_names[-1] == "done"
    assert event_names[-2] == "book_ready"

    started = events[0][1]
    assert started["book_id"] == book["id"]
    assert started["run_id"]
    assert started["provider"] == "mock"
    assert started["degraded"] is False

    outline = events[1][1]["outline"]
    assert [page["index"] for page in outline["pages"]] == list(range(1, page_count + 1))
    assert outline["title"] and outline["moral"]

    page_ready = [data["page"] for event, data in events if event == "page_ready"]
    assert [page["index"] for page in page_ready] == list(range(1, page_count + 1))
    assert all(page["text"].strip() for page in page_ready)
    assert all(page["illustration_prompt"] for page in page_ready)
    # no page may reuse another page's copy (the mock must not return one blob for all)
    assert len({page["text"] for page in page_ready}) == page_count
    # one consistent protagonist across the book
    assert all("小种子" in page["text"] for page in page_ready)

    # per-page micro-ordering: started -> >=1 delta -> ready -> memory_updated
    for index in range(1, page_count + 1):
        started_at = next(i for i, name in enumerate(event_names) if name == "page_started" and events[i][1]["index"] == index)
        ready_at = next(i for i, name in enumerate(event_names) if name == "page_ready" and events[i][1]["page"]["index"] == index)
        deltas = [
            i
            for i, name in enumerate(event_names)
            if name == "page_delta" and events[i][1]["index"] == index
        ]
        assert deltas, f"page {index} has no page_delta frames"
        assert started_at < deltas[0] < deltas[-1] < ready_at
        assert event_names[ready_at + 1] == "memory_updated"
        assert "".join(events[i][1]["text"] for i in deltas) == page_ready[index - 1]["text"]

    # persisted state
    detail = client.get(f"/api/books/{book['id']}").json()
    assert detail["status"] == "ready"
    assert [page["index"] for page in detail["pages"]] == list(range(1, page_count + 1))
    memory = detail["memory"]
    assert memory["last_page_index"] == page_count
    assert memory["rolling_summary"]
    assert memory["bible"]["theme"] == "种子发芽"
    assert memory["character_state"]["小种子"]["role"] == "主角"
    assert len(memory["foreshadow"]) == 1
    assert memory["foreshadow"][0]["payoff_page"] == page_count
    assert memory["foreshadow"][0]["status"] == "paid_off"

    # generation run + trace recorded
    runs = client.get(f"/api/books/{book['id']}/runs").json()
    assert len(runs) == 1
    assert runs[0]["status"] == "succeeded"
    assert runs[0]["page_count"] == page_count
    assert runs[0]["provider"] == "mock"
    assert runs[0]["degraded"] is False
    traces = storage.find("traces", {"book_id": book["id"], "kind": "story"})
    assert traces and traces[-1]["status"] == "ok"


def test_generate_unknown_book_returns_404(client):
    response = client.post("/api/books/bk_missing/generate", json={"page_count": 3})
    assert response.status_code == 404


def test_generate_rejects_finished_book(client, book):
    generate(client, book["id"], page_count=3)
    response = client.post(f"/api/books/{book['id']}/generate", json={"page_count": 3})
    assert response.status_code == 400
    assert response.json()["code"] == "validation_error"


def test_generate_rejects_out_of_range_page_count(client, book):
    response = client.post(f"/api/books/{book['id']}/generate", json={"page_count": 2})
    assert response.status_code == 422


# --- manual edit / versions / optimistic lock --------------------------------


def test_page_update_creates_version_and_edits(client, book, storage):
    generate(client, book["id"], page_count=3)
    page = book_pages(client, book["id"])[0]
    original = page["text"]

    response = client.put(
        f"/api/pages/{page['id']}",
        json={"text": "教师亲手改写的正文。", "title": "新的小标题"},
        params={"version": 1},
    )
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["version"] == 2
    assert updated["text"] == "教师亲手改写的正文。"
    assert updated["title"] == "新的小标题"

    versions = client.get(f"/api/pages/{page['id']}/versions").json()
    assert [item["version"] for item in versions] == [1, 2]
    assert versions[0]["source"] == "generate"
    assert versions[1]["source"] == "manual"
    assert versions[1]["text"] == "教师亲手改写的正文。"

    edits = {row["field"]: row for row in storage.find("edits", {"target_id": page["id"]})}
    assert {"text", "title"} <= set(edits)
    assert edits["text"]["before_text"] == original
    assert edits["text"]["after_text"] == "教师亲手改写的正文。"
    assert edits["text"]["source"] == "teacher"

    # stale write (still claiming version 1) is rejected by the optimistic lock
    conflict = client.put(
        f"/api/pages/{page['id']}",
        json={"text": "并发覆盖"},
        params={"version": 1},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "version_conflict"


def test_page_update_without_version_keeps_last_write(client, book):
    generate(client, book["id"], page_count=3)
    page = book_pages(client, book["id"])[1]
    response = client.put(f"/api/pages/{page['id']}", json={"interaction_hint": "点击画面"})
    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert response.json()["interaction_hint"] == "点击画面"


def test_page_endpoints_return_404(client):
    assert client.get("/api/pages/pg_missing").status_code == 404
    assert client.put("/api/pages/pg_missing", json={"text": "x"}).status_code == 404
    assert client.get("/api/pages/pg_missing/versions").status_code == 404
    assert client.post("/api/pages/pg_missing/approve", json={"approved": True}).status_code == 404
    assert client.post("/api/pages/pg_missing/rewrite", json={"instruction": "改一下"}).status_code == 404
    assert client.post("/api/pages/pg_missing/continue", json={"count": 1}).status_code == 404
    assert client.post("/api/pages/pg_missing/rollback", json={"version": 1}).status_code == 404
    assert client.get("/api/books/bk_missing/runs").status_code == 404


# --- rewrite -----------------------------------------------------------------


def test_rewrite_creates_new_version_with_provider_metadata(client, book, storage):
    generate(client, book["id"], page_count=3)
    page = book_pages(client, book["id"])[1]
    original = page["text"]

    response = client.post(
        f"/api/pages/{page['id']}/rewrite",
        json={"instruction": "把结尾改得更温暖", "tone": "温暖"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["version"] == 2
    assert payload["page"]["version"] == 2
    assert payload["page"]["text"] != original
    assert payload["provider"] == "mock"
    assert payload["degraded"] is False

    versions = client.get(f"/api/pages/{page['id']}/versions").json()
    assert [item["version"] for item in versions] == [1, 2]
    assert versions[-1]["source"] == "rewrite"
    assert versions[-1]["text"] == payload["page"]["text"]

    edits = storage.find("edits", {"target_id": page["id"]})
    assert edits and all(row["after_text"] for row in edits)
    runs = storage.find("generation_runs", {"book_id": book["id"]})
    assert any((row.get("meta_json") or {}).get("action") == "rewrite" for row in runs)
    assert storage.find("traces", {"book_id": book["id"], "name": "story.rewrite"})


# --- continue ----------------------------------------------------------------


def test_continue_appends_pages_and_reindexes_following_pages(client, book, storage):
    generate(client, book["id"], page_count=3)
    pages = book_pages(client, book["id"])
    target = pages[0]
    original_tail_ids = [page["id"] for page in pages[1:]]

    response = client.post(
        f"/api/pages/{target['id']}/continue",
        json={"instruction": "继续往前，发现更多小秘密", "count": 2},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["pages"]) == 2
    assert payload["book"]["page_count"] == 5
    assert payload["provider"] == "mock"
    assert payload["degraded"] is False

    detail = client.get(f"/api/books/{book['id']}").json()
    assert detail["page_count"] == 5
    assert [page["index"] for page in detail["pages"]] == [1, 2, 3, 4, 5]
    # new pages occupy index 2 and 3, the old tail pages were shifted to 4 and 5
    assert [page["id"] for page in detail["pages"]][1:3] == [row["id"] for row in payload["pages"]]
    assert [page["id"] for page in detail["pages"]][3:] == original_tail_ids
    assert all(page["text"].strip() for page in payload["pages"])
    # continuation copy must not reuse the page that used to sit at that index
    assert payload["pages"][0]["text"] != pages[1]["text"]
    assert payload["pages"][0]["text"] != payload["pages"][1]["text"]
    assert payload["pages"][0]["text"] != target["text"]

    for row in payload["pages"]:
        versions = client.get(f"/api/pages/{row['id']}/versions").json()
        assert versions[0]["source"] == "continue"

    runs = storage.find("generation_runs", {"book_id": book["id"]})
    assert any((row.get("meta_json") or {}).get("action") == "continue" for row in runs)
    assert storage.find("traces", {"book_id": book["id"], "name": "story.continue"})


def test_continue_rejects_page_count_overflow(client, book):
    generate(client, book["id"], page_count=15)
    page = book_pages(client, book["id"])[0]
    response = client.post(f"/api/pages/{page['id']}/continue", json={"count": 4})
    assert response.status_code == 400
    assert "上限" in response.json()["detail"]


# --- rollback ----------------------------------------------------------------


def test_rollback_restores_old_content_as_new_version(client, book):
    generate(client, book["id"], page_count=3)
    page = book_pages(client, book["id"])[2]
    original = page["text"]

    client.put(f"/api/pages/{page['id']}", json={"text": "被改坏的一句。"}, params={"version": 1})
    response = client.post(f"/api/pages/{page['id']}/rollback", json={"version": 1})
    assert response.status_code == 200, response.text
    rolled = response.json()
    assert rolled["text"] == original
    assert rolled["version"] == 3

    versions = client.get(f"/api/pages/{page['id']}/versions").json()
    assert [item["version"] for item in versions] == [1, 2, 3]
    assert versions[-1]["source"] == "rollback"
    assert versions[-1]["note"] == "回滚到 v1"

    missing = client.post(f"/api/pages/{page['id']}/rollback", json={"version": 99})
    assert missing.status_code == 404
