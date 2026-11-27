"""Dialogue API tests — sessions, SSE chat ordering, persistence, memory, 404s.

Every test runs through the real ``create_app`` lifespan with Mock providers and a
temporary SQLite database (see ``tests/conftest.py``), so the SSE route, the RAG
index and the message persistence are exercised exactly like production.
"""

from __future__ import annotations

import json

from storycast.config import get_settings


def _seed_character(storage, book):
    """Insert a character + two story pages for the book fixture (direct repository use)."""
    character = storage.insert(
        "characters",
        {
            "book_id": book["id"],
            "name": "小兔子",
            "role": "主角",
            "species": "兔子",
            "gender": "女",
            "age": "5 岁",
            "appearance": "米白色绒毛，长耳朵，红色围巾",
            "personality": "好奇、有点急性子",
            "catchphrase": "哇，好漂亮呀！",
            "motivation": "找到秋天的颜色",
            "relations": [{"name": "兔妈妈", "relation": "妈妈"}],
            "color_palette": ["#F5E6D3", "#E8A87C"],
        },
    )
    storage.insert(
        "pages",
        {
            "book_id": book["id"],
            "index_no": 1,
            "title": "秋天的第一片叶子",
            "text": "小兔子跳进树林，捡起一片红红的枫叶。",
            "character_names": ["小兔子"],
        },
    )
    storage.insert(
        "pages",
        {
            "book_id": book["id"],
            "index_no": 2,
            "title": "兔妈妈的口袋",
            "text": "兔妈妈笑眯眯地把金叶子放进小兔子的口袋。",
            "character_names": ["小兔子", "兔妈妈"],
        },
    )
    return character


def _create_session(client, book_id: str, character_id: str) -> dict:
    response = client.post(
        f"/api/books/{book_id}/dialogue/sessions",
        json={"character_id": character_id},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _parse_sse(response) -> list[tuple[str, dict]]:
    """Parse an SSE body into ``[(event, data), ...]``."""
    frames: list[tuple[str, dict]] = []
    for block in response.text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        event = ""
        data: dict = {}
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data = json.loads(line[len("data:") :].strip())
        if event:
            frames.append((event, data))
    return frames


def _chat(client, session_id: str, message: str, **kwargs) -> list[tuple[str, dict]]:
    response = client.post(
        f"/api/dialogue/sessions/{session_id}/chat",
        json={"message": message, **kwargs},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return _parse_sse(response)


def _frame_index(events: list[str], name: str) -> int:
    return events.index(name)


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------


def test_create_list_detail_and_memory(client, book, storage):
    character = _seed_character(storage, book)
    created = _create_session(client, book["id"], character["id"])

    assert created["book_id"] == book["id"]
    assert created["character_id"] == character["id"]
    assert created["character_name"] == "小兔子"
    assert created["turn_count"] == 0

    sessions = client.get(f"/api/books/{book['id']}/dialogue/sessions").json()
    assert [item["id"] for item in sessions] == [created["id"]]

    detail = client.get(f"/api/dialogue/sessions/{created['id']}").json()
    assert detail["session"]["id"] == created["id"]
    assert detail["messages"] == []

    memory = client.get(f"/api/dialogue/sessions/{created['id']}/memory").json()
    assert memory["turn_count"] == 0
    assert memory["summary"] == ""
    assert memory["last_messages"] == []


def test_missing_dialogue_resources_return_404(client, book, storage):
    character = _seed_character(storage, book)

    assert (
        client.post("/api/books/bk_nope/dialogue/sessions", json={"character_id": character["id"]}).status_code
        == 404
    )
    assert (
        client.post(f"/api/books/{book['id']}/dialogue/sessions", json={"character_id": "ch_nope"}).status_code
        == 404
    )
    assert client.get("/api/books/bk_nope/dialogue/sessions").status_code == 404
    assert client.get("/api/dialogue/sessions/ds_nope").status_code == 404
    assert client.get("/api/dialogue/sessions/ds_nope/memory").status_code == 404
    assert client.post("/api/dialogue/sessions/ds_nope/chat", json={"message": "你好呀"}).status_code == 404


def test_session_rejects_character_from_another_book(client, book, storage):
    other_book = client.post(
        f"/api/courses/{book['course_id']}/books",
        json={"title": "另一本书", "style": "温暖水彩", "page_count": 4},
    ).json()
    foreign = storage.insert(
        "characters",
        {"book_id": other_book["id"], "name": "小熊", "role": "配角"},
    )
    response = client.post(
        f"/api/books/{book['id']}/dialogue/sessions",
        json={"character_id": foreign["id"]},
    )
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# chat (SSE)
# ---------------------------------------------------------------------------


def test_chat_sse_order_citations_faithfulness_and_persistence(client, book, storage):
    character = _seed_character(storage, book)
    session = _create_session(client, book["id"], character["id"])

    frames = _chat(client, session["id"], "你最喜欢秋天的什么呀？")
    events = [event for event, _ in frames]

    assert events[0] == "started"
    assert "delta" in events
    assert events[-1] == "done"
    assert events.count("citations") == 1
    assert events.count("faithfulness") == 1
    assert events.count("message") == 1

    delta_indices = [index for index, event in enumerate(events) if event == "delta"]
    assert max(delta_indices) < _frame_index(events, "citations")
    assert _frame_index(events, "citations") < _frame_index(events, "faithfulness")
    assert _frame_index(events, "faithfulness") < _frame_index(events, "message")

    started = frames[0][1]
    assert started["session_id"] == session["id"]
    assert started["character_name"] == "小兔子"

    streamed = "".join(data.get("text", "") for event, data in frames if event == "delta")
    assert streamed.strip()

    citations = frames[_frame_index(events, "citations")][1]["citations"]
    assert citations, "grounded replies must expose citations"
    for citation in citations:
        assert {"ref_type", "ref_id", "quote", "score"} <= set(citation)
        assert citation["quote"]
        assert 0.0 <= float(citation["score"]) <= 1.0

    faithfulness = frames[_frame_index(events, "faithfulness")][1]["faithfulness"]
    assert 0.0 <= faithfulness["score"] <= 1.0
    assert faithfulness["verdict"] in {"faithful", "minor_drift", "off_character"}
    assert faithfulness["judge"] in {"rule", "rule+llm"}
    assert isinstance(faithfulness["checks"], list) and faithfulness["checks"]
    assert isinstance(faithfulness["unsupported_claims"], list)

    message = frames[_frame_index(events, "message")][1]["message"]
    assert message["role"] == "character"
    assert message["content"] == streamed.strip()
    assert message["citations"] == citations
    assert message["faithfulness"]["score"] == faithfulness["score"]
    assert message["provider"]
    assert message["latency_ms"] >= 0

    # both turns persisted with their citations / report
    rows = storage.find(
        "dialogue_messages", {"session_id": session["id"]}, order_by="created_at ASC, rowid ASC"
    )
    assert [row["role"] for row in rows] == ["user", "character"]
    assert rows[0]["content"] == "你最喜欢秋天的什么呀？"
    assert rows[1]["citations_json"], "character message must persist citations"
    assert rows[1]["faithfulness_json"]["score"] == faithfulness["score"]
    assert rows[1]["provider"] == message["provider"]

    # session detail exposes the same history
    detail = client.get(f"/api/dialogue/sessions/{session['id']}").json()
    assert [item["role"] for item in detail["messages"]] == ["user", "character"]

    # tracer span with faithfulness attached (metrics aggregation relies on it)
    traces = storage.find("traces", {"kind": "dialogue"})
    assert traces, "chat must be traced with kind=dialogue"
    span = traces[-1]
    assert span["payload_json"].get("faithfulness") == faithfulness["score"]
    assert span["book_id"] == book["id"]

    # rolling memory updated
    memory = client.get(f"/api/dialogue/sessions/{session['id']}/memory").json()
    assert memory["turn_count"] == 1
    assert memory["summary"]
    assert len(memory["last_messages"]) == 2
    session_row = client.get(f"/api/dialogue/sessions/{session['id']}").json()["session"]
    assert session_row["turn_count"] == 1


def test_chat_rolling_memory_across_turns(client, book, storage):
    character = _seed_character(storage, book)
    session = _create_session(client, book["id"], character["id"])

    _chat(client, session["id"], "你最喜欢秋天的什么呀？")
    _chat(client, session["id"], "兔妈妈在哪里呀？")

    memory = client.get(f"/api/dialogue/sessions/{session['id']}/memory").json()
    assert memory["turn_count"] == 2
    assert len(memory["last_messages"]) == 4
    assert memory["summary"]

    rows = storage.find("dialogue_messages", {"session_id": session["id"]})
    assert len(rows) == 4


def test_strict_mode_asks_question_instead_of_inventing(client, book, storage):
    character = _seed_character(storage, book)
    session = _create_session(client, book["id"], character["id"])

    frames = _chat(client, session["id"], "请解释一下量子纠缠的原理", strict=True)
    events = [event for event, _ in frames]
    citations = frames[_frame_index(events, "citations")][1]["citations"]
    message = frames[_frame_index(events, "message")][1]["message"]
    faithfulness = frames[_frame_index(events, "faithfulness")][1]["faithfulness"]

    assert citations == []
    assert message["citations"] == []
    assert message["content"].rstrip().endswith(("？", "?"))
    assert message["provider"] == "rule"
    assert faithfulness["verdict"] == "faithful"
    assert any("追问" in check["detail"] for check in faithfulness["checks"])

    rows = storage.find("dialogue_messages", {"session_id": session["id"], "role": "character"})
    assert len(rows) == 1
    assert rows[0]["provider"] == "rule"
    assert rows[0]["citations_json"] == []


# ---------------------------------------------------------------------------
# health
# ---------------------------------------------------------------------------


def test_health_exposes_embedding_provider_status(client):
    payload = client.get("/api/health").json()
    assert payload["checks"]["embedding"] == "ok"
    embedding = payload["embedding"]
    assert embedding["name"] == "hash"
    assert embedding["mode"] == "mock"
    assert embedding["degraded"] is False
    assert embedding["model"]


def test_mock_fixtures_are_registered_offline():
    from storycast.llm.mock import TEXT_HANDLERS, JSON_HANDLERS

    assert "dialogue_reply" in TEXT_HANDLERS
    assert "dialogue_faithfulness" in JSON_HANDLERS

    # deterministic per (character, message) and different across characters
    from storycast.dialogue.mock import dialogue_reply

    context = {
        "character": {"name": "小兔子", "species": "兔子", "catchphrase": "哇，好漂亮呀！"},
        "message": "你好呀",
        "citations": [{"ref_type": "page", "ref_id": "pg_1", "quote": "小兔子捡起枫叶", "score": 0.8}],
    }
    first = dialogue_reply(context)
    assert first == dialogue_reply(context)
    other = dialogue_reply({**context, "character": {"name": "小熊", "species": "熊"}})
    assert first != other


def test_default_faithfulness_threshold_is_configured():
    assert 0.0 < get_settings().dialogue_faithfulness_threshold < 1.0
