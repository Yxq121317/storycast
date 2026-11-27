"""Role-play dialogue routes (owner: dialogue + RAG pipeline).

Endpoints (contract in docs/api.md §5):

* ``POST /books/{book_id}/dialogue/sessions``      create a session for one character
* ``GET  /books/{book_id}/dialogue/sessions``      list sessions
* ``GET  /dialogue/sessions/{session_id}``         session detail + message history
* ``POST /dialogue/sessions/{session_id}/chat``    SSE grounded reply (+ citations, faithfulness)
* ``GET  /dialogue/sessions/{session_id}/memory``  rolling memory snapshot

The chat stream order is fixed: ``started -> delta* -> citations -> faithfulness ->
message -> done``; failures are reported as an ``error`` frame followed by ``done``
(never raised into the ASGI layer) and every turn is wrapped in a
``tracer.span(kind="dialogue")`` with the faithfulness score attached for metrics.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ...dialogue import service as dialogue_service
from ...dialogue.engine import DialogueEngine
from ...dialogue.service import DialogueNotFound
from ...schemas.dialogue import (
    ChatRequest,
    DialogueMemoryOut,
    DialogueSessionCreate,
    DialogueSessionOut,
)
from ..deps import get_app_settings, get_llm_dep, get_storage_dep, get_tracer_dep
from ..sse import frame, sse_response

logger = logging.getLogger("storycast.api.dialogue")

router = APIRouter(tags=["dialogue"])


def _not_found(exc: DialogueNotFound) -> HTTPException:
    return HTTPException(status_code=404, detail=str(exc))


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------


@router.post(
    "/books/{book_id}/dialogue/sessions",
    response_model=DialogueSessionOut,
    status_code=201,
)
async def create_dialogue_session(
    book_id: str,
    payload: DialogueSessionCreate,
    storage: Any = Depends(get_storage_dep),
) -> DialogueSessionOut:
    """Create a role-play session for one character of a book."""
    try:
        return dialogue_service.create_session(
            storage,
            book_id=book_id,
            character_id=payload.character_id,
            title=payload.title,
        )
    except DialogueNotFound as exc:
        raise _not_found(exc) from exc


@router.get(
    "/books/{book_id}/dialogue/sessions",
    response_model=list[DialogueSessionOut],
)
async def list_dialogue_sessions(
    book_id: str,
    storage: Any = Depends(get_storage_dep),
) -> list[DialogueSessionOut]:
    """List a book's dialogue sessions (newest first)."""
    try:
        return dialogue_service.list_sessions(storage, book_id)
    except DialogueNotFound as exc:
        raise _not_found(exc) from exc


@router.get("/dialogue/sessions/{session_id}")
async def get_dialogue_session(
    session_id: str,
    storage: Any = Depends(get_storage_dep),
) -> dict[str, Any]:
    """Session header plus the full message history."""
    try:
        return dialogue_service.session_detail(storage, session_id)
    except DialogueNotFound as exc:
        raise _not_found(exc) from exc


@router.get("/dialogue/sessions/{session_id}/memory", response_model=DialogueMemoryOut)
async def get_dialogue_memory(
    session_id: str,
    storage: Any = Depends(get_storage_dep),
) -> DialogueMemoryOut:
    """Rolling memory snapshot (summary, topics, turn count, recent messages)."""
    try:
        return dialogue_service.memory_snapshot(storage, session_id)
    except DialogueNotFound as exc:
        raise _not_found(exc) from exc


# ---------------------------------------------------------------------------
# chat (SSE)
# ---------------------------------------------------------------------------


@router.post("/dialogue/sessions/{session_id}/chat")
async def chat(
    session_id: str,
    payload: ChatRequest,
    storage: Any = Depends(get_storage_dep),
    llm: Any = Depends(get_llm_dep),
    settings: Any = Depends(get_app_settings),
    tracer: Any = Depends(get_tracer_dep),
):
    """Stream a grounded in-character reply as Server-Sent Events.

    Event order: ``started``, one or more ``delta``, then ``citations``,
    ``faithfulness``, ``message`` and finally ``done``.
    """
    try:
        session = dialogue_service.get_session_row(storage, session_id)
        character = dialogue_service.require_character(
            storage,
            str(session.get("character_id") or ""),
            book_id=str(session.get("book_id") or ""),
        )
    except DialogueNotFound as exc:
        raise _not_found(exc) from exc

    book_id = str(session.get("book_id") or "")
    character_name = str(character.get("name") or "")
    provider = str(getattr(llm, "model", "") or getattr(llm, "name", ""))
    degraded = bool(getattr(llm, "degraded", False))
    engine = DialogueEngine(storage=storage, llm=llm, settings=settings, tracer=tracer)

    async def _events() -> AsyncIterator[str]:
        with tracer.span(
            "dialogue.chat",
            kind="dialogue",
            book_id=book_id,
            provider=provider,
        ) as span:
            span.set("session_id", session_id)
            span.set("character", character_name)
            span.set("strict", payload.strict)
            yield frame(
                "started",
                {
                    "session_id": session_id,
                    "character_name": character_name,
                    "provider": provider,
                    "degraded": degraded,
                },
            )
            try:
                async for event, data in engine.run_turn(
                    session_id,
                    payload.message,
                    top_k=payload.top_k,
                    strict=payload.strict,
                ):
                    if event == "faithfulness":
                        try:
                            span.set("faithfulness", float(data["faithfulness"]["score"]))
                        except (KeyError, TypeError, ValueError):  # pragma: no cover - defensive
                            pass
                    elif event == "citations":
                        span.set("citations", len(data.get("citations") or []))
                    elif event == "message":
                        span.count("messages", 1)
                    yield frame(event, data)
            except Exception as exc:  # noqa: BLE001 - SSE must never raise to ASGI
                logger.exception("dialogue chat failed: session=%s", session_id)
                span.set("error", f"{type(exc).__name__}: {exc}"[:500])
                span.mark_degraded("dialogue chat failed")
                yield frame(
                    "error",
                    {
                        "message": f"{type(exc).__name__}: {exc}"[:300],
                        "recoverable": False,
                    },
                )
        yield frame("done", {})

    return sse_response(_events())


__all__ = ["router"]
