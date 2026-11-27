"""Dialogue session / message persistence and rolling memory.

This module is the only place that knows how a role-play conversation maps onto the
generic repository tables (``dialogue_sessions`` / ``dialogue_messages`` plus the
character/asset lookup used by the API contract).  Routes and the engine call these
helpers so row shapes, ordering and the ``*_out`` mappers stay consistent.
"""

from __future__ import annotations

import re
from typing import Any

from ..mapping import message_out, session_out
from ..prompts.base import clip
from ..schemas.common import new_id
from ..schemas.dialogue import (
    Citation,
    DialogueMemoryOut,
    DialogueMessageOut,
    DialogueSessionOut,
    FaithfulnessReport,
)
from ..storage.db import Storage

HISTORY_WINDOW = 6
MAX_TOPICS = 10
SUMMARY_LIMIT = 300
_TOPIC_SPLIT_RE = re.compile(r"[，。！？、,.!?;；：:\s]+")
_TOPIC_PREFIXES = (
    "请问",
    "能不能",
    "可以",
    "你还记得",
    "还记得",
    "你知道",
    "你觉得",
    "为什么",
    "怎么样",
    "我们",
    "你们",
    "你",
    "我",
)


class DialogueNotFound(LookupError):
    """Raised when a book / character / session required by an endpoint is missing."""


# ---------------------------------------------------------------------------
# lookups
# ---------------------------------------------------------------------------


def require_book(storage: Storage, book_id: str) -> dict[str, Any]:
    """Return the book row or raise :class:`DialogueNotFound`."""
    book = storage.get("books", book_id)
    if not book:
        raise DialogueNotFound(f"book {book_id!r} not found")
    return book


def require_character(storage: Storage, character_id: str, *, book_id: str = "") -> dict[str, Any]:
    """Return a character row (optionally scoped to a book) or raise not-found."""
    character = storage.get("characters", character_id)
    if not character or (book_id and str(character.get("book_id")) != str(book_id)):
        raise DialogueNotFound(f"character {character_id!r} not found")
    return character


def get_session_row(storage: Storage, session_id: str) -> dict[str, Any]:
    """Return a dialogue session row or raise :class:`DialogueNotFound`."""
    session = storage.get("dialogue_sessions", session_id)
    if not session:
        raise DialogueNotFound(f"dialogue session {session_id!r} not found")
    return session


# ---------------------------------------------------------------------------
# mappings
# ---------------------------------------------------------------------------


def avatar_url_for(storage: Storage, character: dict[str, Any]) -> str:
    """Resolve a character's current avatar URL from its asset row (best effort)."""
    asset_id = str(character.get("avatar_asset_id") or "")
    if not asset_id:
        return ""
    asset = storage.get("assets", asset_id)
    return str((asset or {}).get("url") or "")


def character_turn_count(storage: Storage, session_id: str) -> int:
    """Number of character replies in the session (the UI's "rounds")."""
    return storage.count("dialogue_messages", {"session_id": session_id, "role": "character"})


def session_out_for(storage: Storage, row: dict[str, Any]) -> DialogueSessionOut:
    """Map a session row to the API model, enriching it with character info."""
    character = storage.get("characters", str(row.get("character_id") or "")) or {}
    return session_out(
        row,
        character_name=str(character.get("name") or ""),
        avatar_url=avatar_url_for(storage, character),
        turn_count=character_turn_count(storage, str(row.get("id") or "")),
    )


def list_sessions(storage: Storage, book_id: str) -> list[DialogueSessionOut]:
    """All sessions of a book, newest first."""
    require_book(storage, book_id)
    rows = storage.find(
        "dialogue_sessions", {"book_id": book_id}, order_by="created_at DESC, rowid DESC"
    )
    return [session_out_for(storage, row) for row in rows]


def list_messages(storage: Storage, session_id: str) -> list[DialogueMessageOut]:
    """Full chronological message history of a session."""
    rows = storage.find(
        "dialogue_messages",
        {"session_id": session_id},
        order_by="created_at ASC, rowid ASC",
    )
    return [message_out(row) for row in rows]


def session_detail(storage: Storage, session_id: str) -> dict[str, Any]:
    """Contract payload ``{session, messages}`` for the detail endpoint."""
    row = get_session_row(storage, session_id)
    return {
        "session": session_out_for(storage, row),
        "messages": list_messages(storage, session_id),
    }


# ---------------------------------------------------------------------------
# writes
# ---------------------------------------------------------------------------


def create_session(
    storage: Storage,
    *,
    book_id: str,
    character_id: str,
    title: str = "",
) -> DialogueSessionOut:
    """Create a dialogue session for one character of a book."""
    require_book(storage, book_id)
    require_character(storage, character_id, book_id=book_id)
    row = storage.insert(
        "dialogue_sessions",
        {
            "id": new_id("ds"),
            "book_id": book_id,
            "character_id": character_id,
            "title": clip(str(title or "").strip(), 80),
            "memory_json": {},
        },
    )
    return session_out_for(storage, row)


def insert_user_message(storage: Storage, session: dict[str, Any], content: str) -> dict[str, Any]:
    """Persist the child/teacher utterance before generation starts."""
    return storage.insert(
        "dialogue_messages",
        {
            "id": new_id("dm"),
            "session_id": str(session.get("id") or ""),
            "book_id": str(session.get("book_id") or ""),
            "role": "user",
            "content": str(content or ""),
            "citations_json": [],
            "faithfulness_json": {},
            "latency_ms": 0,
            "provider": "",
        },
    )


def insert_character_message(
    storage: Storage,
    session: dict[str, Any],
    *,
    content: str,
    citations: list[Citation],
    faithfulness: FaithfulnessReport | None,
    latency_ms: int,
    provider: str,
) -> DialogueMessageOut:
    """Persist a grounded character reply with its citations and audit report."""
    row = storage.insert(
        "dialogue_messages",
        {
            "id": new_id("dm"),
            "session_id": str(session.get("id") or ""),
            "book_id": str(session.get("book_id") or ""),
            "role": "character",
            "content": str(content or ""),
            "citations_json": [citation.model_dump() for citation in citations],
            "faithfulness_json": faithfulness.model_dump(mode="json") if faithfulness else {},
            "latency_ms": int(latency_ms),
            "provider": str(provider or ""),
        },
    )
    return message_out(row)


# ---------------------------------------------------------------------------
# rolling memory
# ---------------------------------------------------------------------------


def extract_topics(text: str) -> list[str]:
    """Cheap deterministic topic extraction (split on punctuation, drop lead-ins)."""
    topics: list[str] = []
    for segment in _TOPIC_SPLIT_RE.split(str(text or "")):
        segment = segment.strip()
        if not segment:
            continue
        for prefix in _TOPIC_PREFIXES:
            if segment.startswith(prefix) and len(segment) > len(prefix) + 1:
                segment = segment[len(prefix) :].strip()
                break
        if len(segment) < 2:
            continue
        topics.append(clip(segment, 16))
    return list(dict.fromkeys(topics))


def recent_messages(storage: Storage, session_id: str, *, limit: int = HISTORY_WINDOW * 2) -> list[dict[str, Any]]:
    """Last ``limit`` messages, oldest first (used for prompts and faithfulness)."""
    rows = storage.find(
        "dialogue_messages",
        {"session_id": session_id},
        order_by="created_at DESC, rowid DESC",
        limit=limit,
    )
    return list(reversed(rows))


def memory_snapshot(storage: Storage, session_id: str) -> DialogueMemoryOut:
    """Return the rolling memory snapshot exposed by ``GET .../memory``."""
    row = get_session_row(storage, session_id)
    memory = dict(row.get("memory_json") or {})
    last_messages = [
        {
            "id": str(message.get("id") or ""),
            "role": str(message.get("role") or ""),
            "content": str(message.get("content") or ""),
            "created_at": str(message.get("created_at") or ""),
        }
        for message in recent_messages(storage, session_id)
    ]
    topics = [str(topic) for topic in (memory.get("topics") or []) if str(topic)]
    return DialogueMemoryOut(
        summary=str(memory.get("summary") or ""),
        topics=topics,
        turn_count=int(memory.get("turn_count") or character_turn_count(storage, session_id)),
        last_messages=last_messages,
    )


def update_memory(
    storage: Storage,
    session: dict[str, Any],
    *,
    user_text: str,
    reply_text: str,
    character_name: str,
) -> dict[str, Any]:
    """Append one turn to the rolling summary/topics and persist it on the session."""
    session_id = str(session.get("id") or "")
    memory = dict(session.get("memory_json") or {})
    turn_count = int(memory.get("turn_count") or 0) + 1
    topics = [str(topic) for topic in (memory.get("topics") or []) if str(topic)]
    for topic in extract_topics(user_text):
        if topic and topic not in topics:
            topics.append(topic)
    topics = topics[-MAX_TOPICS:]

    recent_turns = [turn for turn in (memory.get("recent_turns") or []) if isinstance(turn, dict)]
    recent_turns.append(
        {
            "user": clip(str(user_text or ""), 60),
            "reply": clip(str(reply_text or ""), 100),
        }
    )
    recent_turns = recent_turns[-HISTORY_WINDOW:]
    summary = clip(
        "；".join(
            f"对方：{turn.get('user', '')}｜{character_name}：{turn.get('reply', '')}"
            for turn in recent_turns
        ),
        SUMMARY_LIMIT,
    )
    last_messages = [
        {
            "role": str(message.get("role") or ""),
            "content": clip(str(message.get("content") or ""), 120),
            "created_at": str(message.get("created_at") or ""),
        }
        for message in recent_messages(storage, session_id)
    ]
    updated = {
        "summary": summary,
        "topics": topics,
        "turn_count": turn_count,
        "recent_turns": recent_turns,
        "last_messages": last_messages,
    }
    storage.update("dialogue_sessions", session_id, {"memory_json": updated})
    return updated


__all__ = [
    "DialogueNotFound",
    "avatar_url_for",
    "character_turn_count",
    "create_session",
    "extract_topics",
    "get_session_row",
    "insert_character_message",
    "insert_user_message",
    "list_messages",
    "list_sessions",
    "memory_snapshot",
    "recent_messages",
    "require_book",
    "require_character",
    "session_detail",
    "session_out_for",
    "update_memory",
]
