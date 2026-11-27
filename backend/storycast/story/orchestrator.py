"""Async story-generation orchestrator: one SSE stream per ``POST /books/{id}/generate``.

Pipeline (contract in ``docs/api.md`` §3)::

    run_started -> outline_ready -> (page_started -> page_delta* -> page_ready -> memory_updated)*
    -> [review_required] -> book_ready -> done

Design notes
------------
* The outline is planned once and stored in ``books.outline_json``; page N is then
  written with the rendered cross-page memory (:mod:`storycast.story.memory`) injected
  into the prompt, so the model cannot contradict earlier pages.
* ``page_delta`` chunks are emitted from the already-validated page text (typewriter
  effect) — the product requires streaming UX without sacrificing schema validation.
* ``review_each_page=true`` generates **exactly one page per call**, then emits
  ``review_required`` and stops; the teacher approves and the frontend calls the same
  endpoint again, which resumes at the first missing page.
* Any failure inside the stream is turned into an ``error`` frame followed by ``done``
  (never an exception escaping into ASGI), and the run row is finalised honestly.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..api.sse import frame
from ..llm.base import JSONGuardError, LLMError
from ..llm.registry import AutoProvider
from ..mapping import page_out
from ..prompts.story import TASK_OUTLINE, TASK_PAGE, outline_messages, page_messages
from ..quality.tracer import Span, Tracer
from ..schemas.story import GenerateStoryRequest, OutlinePage, PageScript, StoryMemory, StoryOutline
from ..storage.db import Storage
from . import memory as memory_engine
from . import service

logger = logging.getLogger("storycast.story.orchestrator")

_DELTA_CHUNK_SIZE = 14
_ALLOWED_BOOK_STATUSES = {"draft", "reviewing"}


# --- request validation ------------------------------------------------------


def validate_generation_request(
    book: dict[str, Any],
    payload: GenerateStoryRequest,
    *,
    max_page_count: int = 16,
) -> int:
    """Validate a generate request before the SSE stream starts; returns page count.

    Raises :class:`ValueError` (mapped to HTTP 400 by the app) for a book that is
    already ``generating``/``ready`` or an unsupported page count.
    """
    status = str(book.get("status") or "draft")
    if status not in _ALLOWED_BOOK_STATUSES:
        raise ValueError(f"绘本当前状态为「{status}」，不能继续生成；请新建绘本或等待当前任务结束")
    page_count = int(payload.page_count)
    if page_count < 3 or page_count > int(max_page_count):
        raise ValueError(f"绘本页数必须在 3 到 {int(max_page_count)} 页之间")
    return page_count


# --- internal state ----------------------------------------------------------


@dataclass
class _GenerationState:
    """Mutable bookkeeping shared by the frame-generating helpers."""

    storage: Storage
    llm: AutoProvider
    tracer: Tracer
    book: dict[str, Any]
    course: dict[str, Any]
    payload: GenerateStoryRequest
    page_count: int
    style: str
    theme: str
    age_group: str
    run_id: str
    provider: str
    degraded: bool = False
    pages_done: int = 0
    final_status: str = ""
    memory: StoryMemory | None = None
    last_page: dict[str, Any] | None = None
    book_id: str = field(default="")

    def __post_init__(self) -> None:
        self.book_id = str(self.book.get("id") or "")


# --- public entry point ------------------------------------------------------


async def generate_story_events(
    *,
    storage: Storage,
    llm: AutoProvider,
    tracer: Tracer,
    book: dict[str, Any],
    course: dict[str, Any],
    payload: GenerateStoryRequest,
    page_count: int,
) -> AsyncIterator[str]:
    """Yield the SSE frames of one generate call (outline → pages → book_ready/done)."""
    book_id = str(book.get("id") or "")
    provider = service.provider_name(llm)
    run = service.start_run(storage, book_id, provider, action="generate", page_count=page_count)
    state = _GenerationState(
        storage=storage,
        llm=llm,
        tracer=tracer,
        book=book,
        course=course,
        payload=payload,
        page_count=page_count,
        style=str(payload.style or book.get("style") or "温暖水彩"),
        theme=str(course.get("theme") or course.get("title") or book.get("title") or ""),
        age_group=str(course.get("grade") or "中班"),
        run_id=str(run["id"]),
        provider=provider,
    )
    try:
        async for chunk in _traced_generation(state):
            yield chunk
    except Exception as exc:  # noqa: BLE001 - the contract is an error frame, not a crash
        logger.warning("story generation failed (book=%s): %s", book_id, exc)
        if not state.final_status:
            service.finish_run(
                storage,
                state.run_id,
                "failed",
                page_count=state.pages_done,
                degraded=state.degraded,
                error=str(exc),
            )
            _restore_book_status(state)
            state.final_status = "failed"
        yield frame(
            "error",
            {
                "message": _friendly_error(exc),
                "recoverable": bool(state.degraded or isinstance(exc, (JSONGuardError, LLMError))),
            },
        )
        yield frame("done", {})
        return
    finally:
        if not state.final_status:
            service.finish_run(
                storage,
                state.run_id,
                "cancelled",
                page_count=state.pages_done,
                degraded=state.degraded,
                error="生成流提前结束（客户端断开或服务中断）",
            )


async def _traced_generation(state: _GenerationState) -> AsyncIterator[str]:
    """Run the generation inside one story span (errors are recorded by the tracer)."""
    with state.tracer.span(
        "story.generate",
        kind="story",
        book_id=state.book_id,
        provider=state.provider,
    ) as span:
        try:
            async for chunk in _generation_frames(state, span):
                yield chunk
        finally:
            span.set("pages", state.pages_done)
            span.set("final_status", state.final_status or "interrupted")
            if state.degraded:
                span.mark_degraded()


async def _generation_frames(state: _GenerationState, span: Span) -> AsyncIterator[str]:
    """The actual pipeline; yields every frame of the stream in contract order."""
    storage = state.storage
    payload = state.payload
    book = state.book

    yield frame(
        "run_started",
        {
            "run_id": state.run_id,
            "book_id": state.book_id,
            "provider": state.provider,
            "degraded": state.degraded,
        },
    )

    # 1) outline -----------------------------------------------------------------
    outline = await _ensure_outline(state)
    yield frame("outline_ready", {"outline": outline.model_dump(mode="json")})

    storage.update(
        "books",
        state.book_id,
        {
            "status": "generating",
            "page_count": state.page_count,
            "style": state.style,
            "synopsis": outline.synopsis or str(book.get("synopsis") or ""),
            "moral": outline.moral or str(book.get("moral") or ""),
            "visual_style": outline.visual_style or state.style,
            "outline_json": outline.model_dump(mode="json"),
        },
    )
    state.book = storage.get("books", state.book_id) or book
    book = state.book

    # 2) memory ------------------------------------------------------------------
    _trim_extra_pages(state)
    pages = service.load_pages(storage, state.book_id)
    memory = service.page_memory(storage, book, state.course, outline)
    memory.bible["style"] = state.style
    if not memory.bible.get("theme"):
        memory.bible["theme"] = state.theme
    if not memory.bible.get("age_group"):
        memory.bible["age_group"] = state.age_group
    state.memory = memory
    plans = service.plan_map(outline)
    main_name = service.main_character_name(outline, pages)
    start_index = _next_missing_index(pages, state.page_count)

    # 3a) per-page pre-review mode: exactly one page per call ---------------------
    if payload.review_each_page:
        if start_index is None:
            unapproved = [row for row in service.load_pages(storage, state.book_id) if row.get("status") != "approved"]
            if not unapproved:
                _finish_success(state, "ready", span)
                yield _book_ready_frame(state)
            else:
                _finish_success(state, "reviewing", span)
                yield _review_required_frame(state, unapproved[0], unapproved)
        else:
            async for chunk in _generate_single_page(
                state, span, start_index, plans.get(start_index), main_name
            ):
                yield chunk
            pages = service.load_pages(storage, state.book_id)
            unapproved = [row for row in pages if row.get("status") != "approved"]
            _finish_success(state, "reviewing", span)
            page_row = state.last_page or next(
                (row for row in pages if int(row.get("index_no") or 0) == start_index), unapproved[0]
            )
            yield _review_required_frame(state, page_row, unapproved)
        yield frame("done", {})
        return

    # 3b) full generation: fill every missing page --------------------------------
    start = start_index if start_index is not None else state.page_count + 1
    for index in range(start, state.page_count + 1):
        async for chunk in _generate_single_page(state, span, index, plans.get(index), main_name):
            yield chunk

    _finish_success(state, "ready", span)
    yield _book_ready_frame(state)
    yield frame("done", {})


# --- pipeline steps ----------------------------------------------------------


async def _ensure_outline(state: _GenerationState) -> StoryOutline:
    """Reuse a stored outline that already covers the book, else plan a new one."""
    stored = service.stored_outline(state.book)
    pages = service.load_pages(state.storage, state.book_id)
    if stored is not None and pages and len(stored.pages) >= state.page_count:
        return _normalize_outline(stored, state.page_count)

    messages = outline_messages(
        course=dict(state.course),
        book=state.book,
        page_count=state.page_count,
        style=state.style,
        extra_instruction=state.payload.extra_instruction,
    )
    context = service.outline_context(
        book=state.book,
        course=state.course,
        page_count=state.page_count,
        style=state.style,
        extra_instruction=state.payload.extra_instruction,
    )
    data, response = await state.llm.complete_json(
        messages, task=TASK_OUTLINE, schema=StoryOutline, context=context
    )
    outline = _normalize_outline(StoryOutline.model_validate(data), state.page_count)
    state.degraded = service.degraded_flag(state.llm, response, current=state.degraded)
    state.storage.update("books", state.book_id, {"outline_json": outline.model_dump(mode="json")})
    return outline


def _normalize_outline(outline: StoryOutline, page_count: int) -> StoryOutline:
    """Force one plan per page index (pads/trims a sloppy model outline)."""
    by_index: dict[int, OutlinePage] = {}
    for page in sorted(outline.pages, key=lambda item: int(item.index)):
        by_index.setdefault(int(page.index), page)
    pages = [
        by_index.get(index) or OutlinePage(index=index, title=f"第{index}页", goal="继续推进故事")
        for index in range(1, page_count + 1)
    ]
    return outline.model_copy(update={"pages": pages})


async def _generate_single_page(
    state: _GenerationState,
    span: Span,
    index: int,
    plan: dict[str, Any] | None,
    main_name: str,
) -> AsyncIterator[str]:
    """Generate, stream and persist one page; yields page_started/delta/ready frames."""
    storage = state.storage
    payload = state.payload
    memory = state.memory or service.page_memory(storage, state.book, state.course)
    state.memory = memory

    title = str((plan or {}).get("title") or f"第{index}页")
    yield frame("page_started", {"index": index, "title": title})

    previous_text = ""
    for row in service.load_pages(storage, state.book_id):
        if int(row.get("index_no") or 0) == index - 1:
            previous_text = str(row.get("text") or "")
            break

    messages = page_messages(
        course=dict(state.course),
        book=state.book,
        page_index=index,
        page_count=state.page_count,
        plan=plan,
        memory_text=memory.render(),
        style=state.style,
        extra_instruction=payload.extra_instruction,
        enable_interaction=payload.enable_interaction,
        previous_text=previous_text,
    )
    context = service.page_context(
        book=state.book,
        course=state.course,
        page_index=index,
        page_count=state.page_count,
        plan=plan,
        memory=memory,
        style=state.style,
        enable_interaction=payload.enable_interaction,
        extra_instruction=payload.extra_instruction,
    )
    data, response = await state.llm.complete_json(
        messages, task=TASK_PAGE, schema=PageScript, context=context
    )
    script = PageScript.model_validate(data)
    if not script.text.strip():
        raise ValueError(f"第 {index} 页生成为空，请重试")
    if not payload.enable_interaction:
        script.interaction_hint = ""
    state.degraded = service.degraded_flag(state.llm, response, current=state.degraded)

    for chunk in _chunk_text(script.text):
        yield frame("page_delta", {"index": index, "text": chunk})
        await asyncio.sleep(0)

    page_status = "reviewing" if payload.review_each_page else "pending"
    row = service.persist_generated_page(
        storage, state.book_id, index, script, status=page_status, source="generate"
    )
    state.last_page = row
    memory_engine.update_memory(
        memory,
        page_index=index,
        title=script.title,
        text=script.text,
        goal=str((plan or {}).get("goal") or ""),
        beats=str((plan or {}).get("beats") or ""),
        character_names=script.character_names,
        main_character_name=main_name,
    )
    storage.update("books", state.book_id, {"memory_json": memory_engine.memory_to_row(memory)})
    state.pages_done += 1
    span.count("pages", 1)

    yield frame("page_ready", {"page": page_out(row).model_dump(mode="json")})
    yield frame(
        "memory_updated",
        {
            "last_page_index": memory.last_page_index,
            "rolling_summary": memory.rolling_summary,
        },
    )


# --- bookkeeping helpers -----------------------------------------------------


def _finish_success(state: _GenerationState, status: str, span: Span) -> None:
    """Persist the terminal book status, memory and the successful run row."""
    patch: dict[str, Any] = {"status": status, "page_count": state.page_count}
    if state.memory is not None:
        patch["memory_json"] = memory_engine.memory_to_row(state.memory)
    state.storage.update("books", state.book_id, patch)
    service.finish_run(
        state.storage,
        state.run_id,
        "succeeded",
        page_count=state.pages_done,
        degraded=state.degraded,
        extra={"final_status": status, "awaiting_review": status == "reviewing"},
    )
    state.final_status = status
    span.set("final_status", status)
    if state.degraded:
        span.mark_degraded()


def _restore_book_status(state: _GenerationState) -> None:
    """Never leave a book stuck in ``generating`` after a failed stream."""
    pages = state.storage.count("pages", {"book_id": state.book_id})
    state.storage.update("books", state.book_id, {"status": "reviewing" if pages else "draft"})


def _book_ready_frame(state: _GenerationState) -> str:
    book_row = state.storage.get("books", state.book_id) or state.book
    pages = service.load_pages(state.storage, state.book_id)
    return frame(
        "book_ready",
        {
            "book": service.book_summary(state.storage, book_row).model_dump(mode="json"),
            "pages": [page_out(row).model_dump(mode="json") for row in pages],
            "degraded": state.degraded,
        },
    )


def _review_required_frame(
    state: _GenerationState,
    page: dict[str, Any],
    pending: Sequence[dict[str, Any]],
) -> str:
    return frame(
        "review_required",
        {
            "page": page_out(page).model_dump(mode="json"),
            "pending": [str(row.get("id")) for row in pending],
            "degraded": state.degraded,
        },
    )


def _trim_extra_pages(state: _GenerationState) -> None:
    """Drop pages beyond the requested page count (shorter regeneration)."""
    for row in service.load_pages(state.storage, state.book_id):
        if int(row.get("index_no") or 0) > state.page_count:
            state.storage.delete_where("page_versions", {"page_id": str(row["id"])})
            state.storage.delete("pages", str(row["id"]))


def _next_missing_index(pages: Sequence[dict[str, Any]], page_count: int) -> int | None:
    existing = {int(row.get("index_no") or 0) for row in pages}
    for index in range(1, page_count + 1):
        if index not in existing:
            return index
    return None


def _chunk_text(text: str, size: int = _DELTA_CHUNK_SIZE) -> list[str]:
    """Split the validated page text into small chunks for the typewriter effect."""
    if not text:
        return [""]
    return [text[start : start + size] for start in range(0, len(text), size)]


def _friendly_error(exc: Exception) -> str:
    """Chinese, user-facing error message for the SSE ``error`` frame."""
    if isinstance(exc, (JSONGuardError, LLMError)):
        return f"模型返回内容不可用，本次生成已中断：{str(exc)[:200]}"
    if isinstance(exc, ValueError):
        return str(exc)
    return f"生成过程出错（{type(exc).__name__}）：{str(exc)[:200]}"


__all__ = ["generate_story_events", "validate_generation_request"]
