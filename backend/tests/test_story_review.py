"""Per-page pre-review loop tests: one page per generate call, approve, resume, error frames."""

from __future__ import annotations

import json


def parse_sse(body: str) -> list[tuple[str, dict]]:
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
                except json.JSONDecodeError:  # pragma: no cover
                    data = {"raw": raw}
        if event:
            events.append((event, data))
    return events


def generate_review(client, book_id: str, page_count: int) -> list[tuple[str, dict]]:
    response = client.post(
        f"/api/books/{book_id}/generate",
        json={"page_count": page_count, "review_each_page": True},
    )
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


def test_review_each_page_generates_one_page_per_call(client, book):
    total = 4
    for expected_index in range(1, total + 1):
        events = generate_review(client, book["id"], total)
        event_names = [event for event, _ in events]

        # stream shape: run_started, outline_ready, exactly one page, review_required, done
        assert event_names[0] == "run_started"
        assert event_names[1] == "outline_ready"
        assert event_names[-1] == "done"
        assert event_names[-2] == "review_required"
        page_ready = [data["page"] for event, data in events if event == "page_ready"]
        assert len(page_ready) == 1, "review mode must generate exactly one page per call"
        page = page_ready[0]
        assert page["index"] == expected_index
        assert page["status"] == "reviewing"
        assert any(event == "memory_updated" for event, _ in events)

        review = next(data for event, data in events if event == "review_required")
        assert review["page"]["id"] == page["id"]
        assert page["id"] in review["pending"]

        detail = client.get(f"/api/books/{book['id']}").json()
        assert detail["status"] == "reviewing"
        assert len(detail["pages"]) == expected_index

        approved = client.post(f"/api/pages/{page['id']}/approve", json={"approved": True})
        assert approved.status_code == 200, approved.text
        review_result = approved.json()
        assert review_result["approved"] is True
        assert review_result["page_index"] == expected_index
        assert review_result["remaining"] == total - expected_index
        if expected_index < total:
            assert client.get(f"/api/books/{book['id']}").json()["status"] == "reviewing"

    detail = client.get(f"/api/books/{book['id']}").json()
    assert detail["status"] == "ready"
    assert [page["status"] for page in detail["pages"]] == ["approved"] * total
    assert [page["index"] for page in detail["pages"]] == list(range(1, total + 1))

    # one generation run per call, all successful
    runs = client.get(f"/api/books/{book['id']}/runs").json()
    assert len(runs) == total
    assert all(run["status"] == "succeeded" for run in runs)

    # the book is final: another generate call is rejected
    finished = client.post(
        f"/api/books/{book['id']}/generate", json={"page_count": total, "review_each_page": True}
    )
    assert finished.status_code == 400


def test_review_rejection_keeps_book_in_review_and_can_be_approved_later(client, book):
    total = 3
    events = generate_review(client, book["id"], total)
    page_one = next(data["page"] for event, data in events if event == "page_ready")

    rejected = client.post(f"/api/pages/{page_one['id']}/approve", json={"approved": False, "note": "再改改"})
    assert rejected.status_code == 200
    rejected_body = rejected.json()
    assert rejected_body["approved"] is False
    assert rejected_body["status"] == "pending"
    assert rejected_body["remaining"] == total
    assert client.get(f"/api/books/{book['id']}").json()["status"] == "reviewing"

    # continue generating the next page despite the rejected page
    second_events = generate_review(client, book["id"], total)
    page_two = next(data["page"] for event, data in second_events if event == "page_ready")
    assert page_two["index"] == 2
    assert client.post(f"/api/pages/{page_two['id']}/approve", json={"approved": True}).status_code == 200

    third_events = generate_review(client, book["id"], total)
    page_three = next(data["page"] for event, data in third_events if event == "page_ready")
    assert page_three["index"] == 3
    assert client.post(f"/api/pages/{page_three['id']}/approve", json={"approved": True}).status_code == 200

    # the previously rejected page still has to be approved before the book is ready
    assert client.get(f"/api/books/{book['id']}").json()["status"] == "reviewing"
    final = client.post(f"/api/pages/{page_one['id']}/approve", json={"approved": True})
    assert final.json()["remaining"] == 0
    assert client.get(f"/api/books/{book['id']}").json()["status"] == "ready"


def test_sse_failure_emits_error_frame_then_done(client, book, storage, monkeypatch):
    from storycast.llm import mock as llm_mock

    def broken_handler(_context: dict) -> dict:
        raise RuntimeError("模拟模型故障")

    monkeypatch.setitem(llm_mock.JSON_HANDLERS, "story_page", broken_handler)

    response = client.post(f"/api/books/{book['id']}/generate", json={"page_count": 3})
    assert response.status_code == 200, "SSE failures must stay inside the stream, not become HTTP 500"
    events = parse_sse(response.text)
    event_names = [event for event, _ in events]
    assert "error" in event_names
    assert event_names[-1] == "done"
    assert event_names.index("error") < event_names.index("done")
    error = next(data for event, data in events if event == "error")
    assert error["message"]
    assert "recoverable" in error

    # the failed stream leaves no half-written page and no stuck book status
    detail = client.get(f"/api/books/{book['id']}").json()
    assert detail["pages"] == []
    assert detail["status"] == "draft"

    runs = client.get(f"/api/books/{book['id']}/runs").json()
    assert len(runs) == 1
    assert runs[0]["status"] == "failed"
    assert runs[0]["error"]
    traces = storage.find("traces", {"book_id": book["id"], "kind": "story"})
    assert traces and traces[-1]["status"] == "error"
