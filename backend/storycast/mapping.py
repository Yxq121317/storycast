"""Row -> API contract mappers (single place that knows the storage column names).

Feature services build their own composite responses, but the plain resource
mappers live here so every route returns identically shaped JSON and the frontend
types stay honest.  Storage already decoded JSON columns, so mappers only rename
columns and coerce primitives.
"""

from __future__ import annotations

import json
from typing import Any

from .schemas.character import AssetOut, CharacterOut, CharacterRelation, PropOut
from .schemas.course import BookOut, CourseOut, PageOut, PageVersionOut
from .schemas.dialogue import Citation, DialogueMessageOut, DialogueSessionOut, FaithfulnessReport
from .schemas.interactive import InteractivePageOut
from .schemas.metrics import TraceOut
from .schemas.story import CharacterState, ForeshadowItem, StoryMemoryOut


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def course_out(row: dict[str, Any], *, book_count: int = 0, cover_url: str = "") -> CourseOut:
    return CourseOut(
        id=row["id"],
        title=row.get("title", ""),
        subject=row.get("subject", "语言"),
        grade=row.get("grade", "中班"),
        theme=row.get("theme", ""),
        summary=row.get("summary", ""),
        story_idea=row.get("story_idea", ""),
        cover_url=cover_url,
        book_count=book_count,
        created_at=row.get("created_at", ""),
        updated_at=row.get("updated_at", ""),
    )


def book_out(row: dict[str, Any], *, page_ready_count: int = 0, character_count: int = 0, cover_url: str = "") -> BookOut:
    return BookOut(
        id=row["id"],
        course_id=row.get("course_id", ""),
        title=row.get("title", ""),
        style=row.get("style", "温暖水彩"),
        page_count=int(row.get("page_count") or 0),
        status=row.get("status", "draft"),
        synopsis=row.get("synopsis", ""),
        moral=row.get("moral", ""),
        cover_url=cover_url,
        page_ready_count=page_ready_count,
        character_count=character_count,
        created_at=row.get("created_at", ""),
        updated_at=row.get("updated_at", ""),
    )


def page_out(row: dict[str, Any]) -> PageOut:
    return PageOut(
        id=row["id"],
        book_id=row.get("book_id", ""),
        index=int(row.get("index_no") or 0),
        title=row.get("title", ""),
        text=row.get("text", ""),
        illustration_prompt=row.get("illustration_prompt", ""),
        character_names=[str(name) for name in _as_list(row.get("character_names"))],
        interaction_hint=row.get("interaction_hint", ""),
        status=row.get("status", "pending"),
        version=int(row.get("version") or 1),
        created_at=row.get("created_at", ""),
        updated_at=row.get("updated_at", ""),
    )


def page_version_out(row: dict[str, Any]) -> PageVersionOut:
    return PageVersionOut(
        id=row["id"],
        page_id=row.get("page_id", ""),
        version=int(row.get("version") or 1),
        title=row.get("title", ""),
        text=row.get("text", ""),
        illustration_prompt=row.get("illustration_prompt", ""),
        source=row.get("source", "generate"),
        note=row.get("note", ""),
        created_at=row.get("created_at", ""),
    )


def character_out(row: dict[str, Any], *, avatar_url: str = "") -> CharacterOut:
    relations = [
        CharacterRelation(name=str(item.get("name", "")), relation=str(item.get("relation", "")))
        for item in _as_list(row.get("relations"))
        if isinstance(item, dict)
    ]
    return CharacterOut(
        id=row["id"],
        book_id=row.get("book_id", ""),
        name=row.get("name", ""),
        role=row.get("role", "主角"),
        species=row.get("species", ""),
        gender=row.get("gender", ""),
        age=row.get("age", ""),
        appearance=row.get("appearance", ""),
        personality=row.get("personality", ""),
        catchphrase=row.get("catchphrase", ""),
        motivation=row.get("motivation", ""),
        relations=relations,
        color_palette=[str(color) for color in _as_list(row.get("color_palette"))],
        prompt=row.get("prompt", ""),
        negative_prompt=row.get("negative_prompt", ""),
        prompt_status=row.get("prompt_status", "draft"),
        source=row.get("source", "llm_extract"),
        avatar_asset_id=row.get("avatar_asset_id", ""),
        avatar_url=avatar_url,
        created_at=row.get("created_at", ""),
        updated_at=row.get("updated_at", ""),
    )


def prop_out(row: dict[str, Any]) -> PropOut:
    return PropOut(
        id=row["id"],
        book_id=row.get("book_id", ""),
        name=row.get("name", ""),
        description=row.get("description", ""),
        prompt=row.get("prompt", ""),
        prompt_status=row.get("prompt_status", "draft"),
        source=row.get("source", "llm_extract"),
        created_at=row.get("created_at", ""),
    )


def asset_out(row: dict[str, Any]) -> AssetOut:
    return AssetOut(
        id=row["id"],
        book_id=row.get("book_id", ""),
        owner_type=row.get("owner_type", "character"),
        owner_id=row.get("owner_id", ""),
        kind=row.get("kind", "character_image"),
        url=row.get("url", ""),
        path=row.get("path", ""),
        mime=row.get("mime", "image/png"),
        width=int(row.get("width") or 0),
        height=int(row.get("height") or 0),
        transparent=bool(row.get("transparent")),
        provider=row.get("provider", ""),
        prompt=row.get("prompt", ""),
        source_asset_id=row.get("source_asset_id", ""),
        created_at=row.get("created_at", ""),
    )


def interactive_out(row: dict[str, Any], *, page_index: int = 0) -> InteractivePageOut:
    return InteractivePageOut(
        id=row["id"],
        book_id=row.get("book_id", ""),
        page_id=row.get("page_id", ""),
        page_index=page_index,
        title=row.get("title", ""),
        kind=row.get("kind", "tap"),
        description=row.get("description", ""),
        html=row.get("html", ""),
        css=row.get("css", ""),
        js=row.get("js", ""),
        status=row.get("status", "draft"),
        provider=row.get("provider", ""),
        degraded=bool(row.get("degraded")),
        created_at=row.get("created_at", ""),
        updated_at=row.get("updated_at", ""),
    )


def session_out(row: dict[str, Any], *, character_name: str = "", avatar_url: str = "", turn_count: int = 0) -> DialogueSessionOut:
    memory = row.get("memory_json") or {}
    return DialogueSessionOut(
        id=row["id"],
        book_id=row.get("book_id", ""),
        character_id=row.get("character_id", ""),
        character_name=character_name,
        avatar_url=avatar_url,
        title=row.get("title", "") or f"和{character_name or '角色'}聊天",
        turn_count=turn_count,
        summary=str(memory.get("summary", "")) if isinstance(memory, dict) else "",
        created_at=row.get("created_at", ""),
        updated_at=row.get("updated_at", ""),
    )


def message_out(row: dict[str, Any]) -> DialogueMessageOut:
    citations = [
        Citation(**item) for item in _as_list(row.get("citations_json")) if isinstance(item, dict)
    ]
    raw_faithfulness = row.get("faithfulness_json")
    faithfulness: FaithfulnessReport | None = None
    if isinstance(raw_faithfulness, dict) and raw_faithfulness:
        try:
            faithfulness = FaithfulnessReport.model_validate(raw_faithfulness)
        except Exception:  # pragma: no cover - tolerate old rows
            faithfulness = None
    return DialogueMessageOut(
        id=row["id"],
        session_id=row.get("session_id", ""),
        role=row.get("role", "character"),
        content=row.get("content", ""),
        citations=citations,
        faithfulness=faithfulness,
        latency_ms=int(row.get("latency_ms") or 0),
        provider=row.get("provider", ""),
        created_at=row.get("created_at", ""),
    )


def trace_out(row: dict[str, Any]) -> TraceOut:
    payload = row.get("payload_json")
    return TraceOut(
        trace_id=row.get("trace_id", ""),
        name=row.get("name", ""),
        kind=row.get("kind", "story"),
        status=row.get("status", "ok"),
        book_id=row.get("book_id", ""),
        latency_ms=int(row.get("latency_ms") or 0),
        provider=row.get("provider", ""),
        degraded=bool(row.get("degraded")),
        payload=payload if isinstance(payload, dict) else {},
        created_at=row.get("created_at", ""),
    )


def memory_out(row: dict[str, Any] | None) -> StoryMemoryOut | None:
    if not isinstance(row, dict) or not row:
        return None
    character_state: dict[str, CharacterState] = {}
    for name, state in (row.get("character_state") or {}).items():
        if isinstance(state, dict):
            state = {**state, "name": state.get("name") or name}
            try:
                character_state[name] = CharacterState.model_validate(state)
            except Exception:  # pragma: no cover - tolerate partial memory
                continue
    foreshadow: list[ForeshadowItem] = []
    for item in row.get("foreshadow") or []:
        if isinstance(item, dict):
            try:
                foreshadow.append(ForeshadowItem.model_validate(item))
            except Exception:  # pragma: no cover
                continue
    return StoryMemoryOut(
        bible=row.get("bible") or {},
        character_state=character_state,
        rolling_summary=row.get("rolling_summary", ""),
        foreshadow=foreshadow,
        last_page_index=int(row.get("last_page_index") or 0),
    )


__all__ = [
    "asset_out",
    "book_out",
    "character_out",
    "course_out",
    "interactive_out",
    "memory_out",
    "message_out",
    "page_out",
    "page_version_out",
    "prop_out",
    "session_out",
    "trace_out",
]
